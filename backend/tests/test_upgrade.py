"""An upgrade on a running install, and going back if it goes wrong.

The origin here is a real git repository cloned from this tree, with real
commits on top: a version bump, a new migration, and (for the failure case) a
migration that cannot run. The install script runs for real into a temp root,
so the whole path is the one a box takes.

The systemctl here is not a recorder: it starts and stops a real stub process
that writes stick.pid and the build record the way the agent does at its own
boot, because the install's no-op rule asks the running process which build it
loaded. A box with nothing running cannot answer, and every re-run restarts it
- which is correct, and cannot show a no-op.
"""
import json
import os
import shutil
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
INSTALL = os.path.join(ROOT, "deploy", "install.sh")


def _git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], check=True,
                          capture_output=True, text=True).stdout.strip()


SKIP = {".git", "android", "docs/chats", "__pycache__", ".pytest_cache"}


def _origin(tmp_path):
    """A repository made from the working tree, which the install can clone
    from. The working tree, not HEAD: the row is proven before it is
    committed, so the test has to see the same files a person would."""
    src = tmp_path / "origin-src"
    src.mkdir()
    for name in os.listdir(ROOT):
        if name in SKIP or name.startswith(".git"):
            continue
        s = os.path.join(ROOT, name)
        d = os.path.join(str(src), name)
        if os.path.isdir(s):
            shutil.copytree(s, d, ignore=shutil.ignore_patterns(
                "__pycache__", ".pytest_cache", "chats", "legacy", "*.pyc"))
        else:
            shutil.copy2(s, d)
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(src), "add", "-A"], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(src), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "one"], check=True,
                   capture_output=True)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)],
                   check=True, capture_output=True)
    return src, bare


def _commit_version(src, bare, version, migration_ok=True):
    """A release commit: VERSION bumped, and one more migration."""
    with open(src / "VERSION", "w") as f:
        f.write(version + "\n")
    mig = src / "backend" / "stick" / "migrations.py"
    text = mig.read_text()
    n = int(text.split("CURRENT = ", 1)[1].split()[0]) + 1
    if migration_ok:
        body = (f'''
def _v{n}(db, schema: str = "") -> None:
    """added in {version}: a column, and a row so the change is real"""
    if "upgrade_marker" not in _columns(db, "kv"):
        db.execute("ALTER TABLE kv ADD COLUMN upgrade_marker TEXT DEFAULT ''")
    db.execute("INSERT INTO kv(k, v) VALUES ('upgraded_to', '{version}') "
               "ON CONFLICT(k) DO UPDATE SET v=excluded.v")
''')
        down = ""
    else:
        body = (f'''
def _v{n}(db, schema: str = "") -> None:
    """added in {version}: planted failure"""
    raise RuntimeError("this migration cannot run")
''')
        down = ""
    text = text.replace("# ------------------------------------------------------------------- the list",
                        body + "\n# ------------------------------------------------------------------- the list")
    text = text.replace("CURRENT = ", "CURRENT = ", 1)
    text = text.replace(f"CURRENT = {n - 1}", f"CURRENT = {n}", 1)
    marker = "MIGRATIONS = [\n"
    assert marker in text
    text = text.replace(
        marker,
        marker + f"    Migration({n}, \"v{n}\", _v{n}, data=True, "
                 f"what=\"added in {version}\"),\n", 1)
    mig.write_text(text)
    subprocess.run(["git", "-C", str(src), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qam", f"release {version}"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "push", "-q", str(bare), "main"],
                   check=True, capture_output=True)


STUB = '''\
import os, signal, sys, time

# a real systemd starts the unit with none of the install's files in its hands.
# This one is launched from inside the install, so without this it holds that
# run's install lock (fd 9) for as long as it lives, and the next run refuses
# with "another install is running on this box".
os.closerange(3, 4096)

data, prefix, pidfile = sys.argv[1:4]

def ticks(pid):
    with open("/proc/%d/stat" % pid, "rb") as f:
        raw = f.read().decode("utf-8", "replace")
    return raw[raw.rindex(")") + 2:].split()[19]

try:
    with open(os.path.join(prefix, "backend/stick/BUILD")) as f:
        build = f.read().strip()[:12]
except OSError:
    build = "unknown"

os.makedirs(data, exist_ok=True)
record = os.path.join(data, ".running-build")
pid_path = os.path.join(data, "stick.pid")
with open(pid_path, "w") as f:
    f.write(str(os.getpid()))
with open(record, "w") as f:
    f.write("%s %d %s\\n" % (build, os.getpid(), ticks(os.getpid())))

def stop(*_a):
    # only what this process wrote: a restart may already have written its own
    for p in (record, pid_path):
        try:
            if open(p).read().split()[1 if p == record else 0] == str(os.getpid()):
                os.remove(p)
        except (OSError, IndexError):
            pass
    sys.exit(0)

signal.signal(signal.SIGTERM, stop)
while True:
    time.sleep(0.1)
'''


def _fakebin(tmp_path):
    """systemctl that starts and stops a real stub process.

    The install's no-op rule asks the running process which build it loaded, so
    a box with nothing running cannot answer and every re-run restarts - which
    is right, and cannot show a no-op. This is the smallest service that can be
    started, stopped and asked: a real process that writes stick.pid and the
    boot record from the build stamp in the tree, as the agent does at its own
    boot. `restart` does not return until the record is there, so a run that
    follows sees a booted process and not a race.
    """
    b = tmp_path / "fakebin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "systemctl.log"
    pidfile = tmp_path / "service.pid"
    stub = tmp_path / "stub_service.py"
    stub.write_text(STUB)
    (b / "systemctl").write_text(textwrap.dedent(f"""\
        #!/bin/sh
        echo "$@" >> {log}
        pid=""
        [ -f {pidfile} ] && pid=$(cat {pidfile})
        alive() {{
          [ -n "$pid" ] || return 1
          [ -d /proc/$pid ] || return 1
          case "$(awk '{{ sub(/.*\\) /, ""); print $1 }}' /proc/$pid/stat 2>/dev/null)" in
            Z) return 1 ;;
          esac
          return 0
        }}
        case "$1" in
          is-active) alive && exit 0; exit 3 ;;
          stop) alive && kill "$pid" 2>/dev/null; rm -f {pidfile}; exit 0 ;;
          restart|start)
            alive && kill "$pid" 2>/dev/null
            rm -f {pidfile}
            sleep 0.1
            nohup python3 {stub} "$STICK_ROOT/var/lib/stick/data" \\
              "$STICK_ROOT/opt/stick" {pidfile} >/dev/null 2>&1 &
            echo $! > {pidfile}
            i=0
            while [ $i -lt 100 ]; do
              [ -f "$STICK_ROOT/var/lib/stick/data/.running-build" ] && break
              sleep 0.05; i=$((i+1))
            done
            exit 0 ;;
        esac
        exit 0
    """))
    (b / "runuser").write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
    for f in ("systemctl", "runuser"):
        os.chmod(b / f, 0o755)
    return b, log


def _env(tmp_path, repo, fakebin):
    e = dict(os.environ)
    e.update({"PATH": f"{fakebin}:{e['PATH']}",
              "STICK_ROOT": str(tmp_path / "root"),
              "STICK_REPO": str(repo), "STICK_BRANCH": "main",
              "STICK_TEST_FAST": "1",
              "STICK_TG_TOKEN": "123:fake", "STICK_TG_USER_ID": "424242",
              "OPENROUTER_API_KEY": "sk-or-test"})
    return e


def _install(tmp_path, repo, fakebin, *args):
    return subprocess.run(["bash", INSTALL, *args],
                          env=_env(tmp_path, repo, fakebin),
                          capture_output=True, text=True, timeout=300)


@pytest.fixture()
def box(tmp_path):
    src, bare = _origin(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    r = _install(tmp_path, bare, fakebin)
    assert r.returncode == 0, r.stdout + r.stderr
    root = tmp_path / "root"
    data = root / "var/lib/stick"
    # his data, written by the running version: the db lives in the dir the
    # config's paths.data points at, and the upgrade record sits beside it
    import sqlite3
    datadir = data / "data"
    os.makedirs(datadir / "backups", exist_ok=True)
    db = datadir / "stick.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, "
                "v TEXT NOT NULL)")
    con.execute("INSERT INTO kv(k, v) VALUES ('his_memory', 'he likes tea')")
    con.commit()
    con.execute("PRAGMA user_version=3")
    con.commit()
    con.close()
    cfg = (root / "etc/stick/config.yaml").read_text()
    keys = (root / "etc/stick/stick.env").read_text()
    yield {"tmp": tmp_path, "src": src, "bare": bare, "fakebin": fakebin,
           "log": log, "root": root, "data": data, "datadir": datadir,
           "db": db, "cfg": cfg, "keys": keys}
    _stop_the_service(tmp_path)


def _stop_the_service(tmp_path):
    """The stub the fake systemctl started, so it does not outlive its box."""
    pidfile = tmp_path / "service.pid"
    try:
        pid = int(pidfile.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass
    pidfile.unlink(missing_ok=True)


def _restarts(box):
    return box["log"].read_text().count("restart solus")


def _pid(box):
    """The service process the fake systemctl last started."""
    return int((box["tmp"] / "service.pid").read_text().strip())


def _head(box):
    return _git(box["root"] / "opt/stick", "rev-parse", "HEAD")


def _running_build(box):
    """The build the running process says it loaded, tied to /proc.

    Not `git rev-parse HEAD`: the tree is what the question is being asked
    against, and the answer has to come from the process. The record is the
    line the process wrote at its boot; /proc is what says the pid in it is
    still that process and not a number the kernel has handed on.
    """
    rec = (box["datadir"] / ".running-build").read_text().split()
    assert len(rec) == 3, rec
    build, pid, ticks = rec
    with open(f"/proc/{pid}/stat", "rb") as f:
        raw = f.read().decode("utf-8", "replace")
    assert raw[raw.rindex(")") + 2:].split()[19] == ticks, \
        f"the record's start time is not the running pid {pid}'s"
    return build


def _read_kv(db):
    import sqlite3
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return dict(con.execute("SELECT k, v FROM kv").fetchall())
    finally:
        con.close()


def test_an_upgrade_keeps_his_data_config_and_keys(box):
    _commit_version(box["src"], box["bare"], "1.0.1")
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0, r.stdout + r.stderr
    # it is the new version now
    assert "upgrade preflight" in r.stdout
    assert (box["root"] / "opt/stick/VERSION").read_text().strip() == "1.0.1"
    # his data is there, and the migration really ran on it
    kv = _read_kv(box["db"])
    assert kv["his_memory"] == "he likes tea"
    assert kv["upgraded_to"] == "1.0.1"
    # config and keys are untouched
    assert (box["root"] / "etc/stick/config.yaml").read_text() == box["cfg"]
    assert (box["root"] / "etc/stick/stick.env").read_text() == box["keys"]
    # and the version it came from is recorded, with the backup
    rec = json.loads((box["datadir"] / ".previous-version").read_text())
    assert rec["version"] == "1.0.0"
    assert rec["schema"] == 3
    assert rec["backup"] and os.path.exists(rec["backup"])


def test_a_rollback_puts_the_previous_version_back_with_the_same_data(box):
    _commit_version(box["src"], box["bare"], "1.0.1")
    assert _install(box["tmp"], box["bare"], box["fakebin"]).returncode == 0
    r = _install(box["tmp"], box["bare"], box["fakebin"], "--rollback")
    assert r.returncode == 0, r.stdout + r.stderr
    # the code is the old version again
    assert (box["root"] / "opt/stick/VERSION").read_text().strip() == "1.0.0"
    # the data went back with it, because the old build reads schema 3
    assert "restored" in r.stdout
    kv = _read_kv(box["db"])
    assert kv["his_memory"] == "he likes tea"
    assert "upgraded_to" not in kv
    # config and keys were never touched
    assert (box["root"] / "etc/stick/config.yaml").read_text() == box["cfg"]
    assert (box["root"] / "etc/stick/stick.env").read_text() == box["keys"]
    # and the record is consumed, so a second rollback says there is nothing
    assert not (box["datadir"] / ".previous-version").exists()


def test_a_migration_that_cannot_run_changes_nothing(box):
    _commit_version(box["src"], box["bare"], "1.0.1", migration_ok=False)
    before = _read_kv(box["db"])
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode != 0
    out = r.stdout + r.stderr
    assert "cannot run" in out
    assert "this migration cannot run" in out
    assert "still running" in out
    # the code is still the old version, and his data is exactly as it was
    assert (box["root"] / "opt/stick/VERSION").read_text().strip() == "1.0.0"
    assert _read_kv(box["db"]) == before
    assert not (box["datadir"] / ".previous-version").exists()


def test_a_second_upgrade_is_a_no_op(box):
    """Nothing changed, so nothing is installed and nothing is restarted.

    This row was red on a clean main: the second upgrade printed "already
    current" and restarted the agent anyway. The install's only route to the
    process was the app API, the install's own default config turns that API
    off, so "could not be asked" was every box and a re-run restarted a working
    agent every time. The operator's usual reason to re-run an install is that
    the agent is not answering; interrupting it again is the one thing that
    must not happen when there is nothing to do.
    """
    _commit_version(box["src"], box["bare"], "1.0.1")
    assert _install(box["tmp"], box["bare"], box["fakebin"]).returncode == 0
    restarts = _restarts(box)
    pid = _pid(box)
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already current" in r.stdout
    assert "nothing changed: not restarting it" in r.stdout
    # nothing restarted, and it is the same process rather than a new one on
    # the same code
    assert _restarts(box) == restarts, box["log"].read_text()
    assert _pid(box) == pid
    # and nothing was installed over it
    assert (box["root"] / "etc/stick/config.yaml").read_text() == box["cfg"]
    assert (box["root"] / "etc/stick/stick.env").read_text() == box["keys"]
    assert (box["root"] / "opt/stick/VERSION").read_text().strip() == "1.0.1"
    # the process it left alone is still on the code the upgrade put there
    assert _running_build(box) == _head(box)[:12]


def test_a_record_from_a_process_that_is_gone_is_not_this_code(box):
    """The record is evidence only while /proc shows the same process.

    A record left behind by a process that has died, or one whose pid the
    kernel has since handed to something else, says nothing about what is
    running now - and a box that trusted it would leave a stale process behind
    a green result, which is the failure the whole rule exists to stop.
    """
    _commit_version(box["src"], box["bare"], "1.0.1")
    assert _install(box["tmp"], box["bare"], box["fakebin"]).returncode == 0
    head = _head(box)[:12]
    record = box["datadir"] / ".running-build"
    dead = _a_pid_that_cannot_exist()
    before = _restarts(box)
    record.write_text(f"{head} {dead} 99\n")
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert _restarts(box) == before + 1, box["log"].read_text()
    assert "could not be" in r.stdout or "the app API is off" in r.stdout
    # and the same when the pid is a live one with another process's start time
    before = _restarts(box)
    live_pid = _pid(box)
    record.write_text(f"{head} {live_pid} 1\n")
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert _restarts(box) == before + 1, box["log"].read_text()


def _a_pid_that_cannot_exist():
    try:
        with open("/proc/sys/kernel/pid_max") as f:
            return int(f.read().strip())
    except OSError:
        return 1 << 22


def test_a_real_upgrade_restarts_once_and_the_process_is_on_the_new_sha(box):
    """The other direction, so the no-op cannot be bought with a stale process.

    A changed code needs exactly one restart, and what is left running has to
    be the commit that landed - read from the process, not from the tree the
    process is being compared against.
    """
    before_head = _head(box)
    before_pid = _pid(box)
    before_restarts = _restarts(box)
    _commit_version(box["src"], box["bare"], "1.0.1")
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already current" not in r.stdout
    assert "upgrade preflight" in r.stdout
    assert _restarts(box) == before_restarts + 1, box["log"].read_text()
    new_head = _head(box)
    assert new_head != before_head
    assert (box["root"] / "opt/stick/VERSION").read_text().strip() == "1.0.1"
    # a new process, on the commit that landed: the record is the line it
    # wrote at its own boot, and /proc says the pid in it is the live one
    assert _pid(box) != before_pid
    assert _running_build(box) == new_head[:12]
    # the stamp it loaded agrees, so the two cannot drift apart quietly
    assert (box["root"] / "opt/stick/backend/stick/BUILD").read_text() \
        .strip() == new_head[:12]
    # and the migration really ran on his data, so this was an upgrade and not
    # a reinstall
    assert _read_kv(box["db"])["upgraded_to"] == "1.0.1"


def test_a_no_op_restarts_when_the_code_moved_under_the_process(box):
    """The 12-18 defect, now caught by the process's own answer.

    The deploy wrapper checked the code out and left the old process running.
    Nothing is left for the install to install - the files are already the
    commit asked for - so only the process can say it is on something else.
    """
    _commit_version(box["src"], box["bare"], "1.0.1")
    assert _install(box["tmp"], box["bare"], box["fakebin"]).returncode == 0
    before_pid = _pid(box)
    before_restarts = _restarts(box)
    _commit_version(box["src"], box["bare"], "1.0.2")
    prefix = box["root"] / "opt/stick"
    _git(prefix, "fetch", "-q", "origin")
    want = _git(box["src"], "rev-parse", "HEAD")
    _git(prefix, "checkout", "-q", "-f", "--detach", want)
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already current" in r.stdout
    # it named what the process is on rather than reporting success over it
    assert "the process wrote at its boot that it is on" in r.stdout, r.stdout
    assert _restarts(box) == before_restarts + 1, box["log"].read_text()
    assert _pid(box) != before_pid
    assert _running_build(box) == want[:12]
