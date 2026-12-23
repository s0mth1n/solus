"""Deploy rehearsal: the whole deploy on a box that has never had Stick.

`deploy/install.sh` is the only path onto his VPS, and until this module the
last mile of it (preflight, start, "stick up", health) could only ever run on
that VPS: the test root skipped it and the smoke test built its own config by
hand. So the one path nobody could rehearse was the one that had to work.

This runs the real installer, into an empty root, with nothing of Stick in it,
then does what systemd would do - preflight, start, wait for "stick up",
health - then proves a message comes in and an answer goes out, then kills the
process the way a reboot does and proves the data is still there and a second
answer still works.

Two things stand in for the outside world, both loopback and both only in
this process: a Telegram Bot API stub and an OpenAI-compatible model stub.
The installer's own config is what the preflight, the start and the health
check use; the first answer runs against a copy of that config whose first
provider points at the model stub, because a rehearsal box has no provider
key. Nothing else in the copy differs, and the transcript says so.

`python -m stick --rehearse` prints one PASS or FAIL line per check and exits
0 only when every check passes. Nothing here touches a real host: no root, no
systemd, no network beyond loopback.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

from . import smoke

OWNER_ID = smoke.OWNER_ID
FAKE_TOKEN = smoke.FAKE_TOKEN
REHEARSAL_KEY = "rehearsal-not-a-key"

#: the ref the upgrade and rollback rehearsals install first, resolved with
#: `git rev-parse --verify rehearsal-old^{commit}`. A REF AND NOT A SHA (main
#: 12-21): the sha this used to carry, 64f80c7, was orphaned by a history
#: rewrite and is not an object in this repository at all, so both rehearsals
#: skipped for two days while their file read "1 passed, 1 skipped" (#490). A
#: tag is cut at a commit and travels with it; a bare sha is a hex string that
#: can stop naming anything, and when it does nobody can act on it.
OLD_REV_REF = "rehearsal-old"
#: The commit that ref is cut at: 6e58356b, 12-19 22:59, the last revision
#: before the schema-7 migration landed - a build the rollback can return to.
#:
#: WHY NOT AN OLDER ONE (measured 12-21, not guessed). The pin has to be a
#: revision whose store the rollback can put back, and a rollback restores the
#: backup taken just before the LAST migration. Rolling back across four
#: migrations therefore leaves a schema-6 store in front of a build that reads
#: 3, and that build refuses it: "this database is at schema version 6, and
#: this build knows 3". Measured with the 1.0.0 release (80095307, 12-16): 10
#: of 14 checks pass, and the ones that fail are the rollback and both answers
#: after it. The commit that first added deploy/install.sh (ae55dda2, 12-16
#: 09:57) is older still and carries no VERSION at all, so `python -m stick
#: --version` there cannot say 1.0.0 and the version checks fail on it.
#:
#: So the pin is the version the last upgrade replaced, which is what a
#: rollback is for. It is also a pin that goes stale: when a second migration
#: lands on top of schema 7 the pin is two steps behind and these rehearsals go
#: red. That is the product's rollback limit showing up here, not a defect in
#: the pin, and the fix belongs to the rollback (restore the backup at the
#: schema the old build reads, not the newest one) - #495.
#:
#: THE PIN MOVES WHEN A MIGRATION LANDS, AND THE REHEARSAL GOING RED IS WHAT
#: TELLS YOU ONE DID. So the next person meets a red that names its own cause:
#: "this database is at schema version N, and this build knows M" out of the
#: rollback, two steps behind, with this comment at the pin.
#:
#: Kept only as a fallback for a checkout that has the commit but not the tag -
#: an old clone, or a fetch that brought no tags - so a box that can still
#: install the old revision does not skip over a missing tag. When neither
#: resolves, old_rev_needs() names the REF: "rehearsal-old is not here, fetch
#: it" is something a person can act on, and a hex string is not.
OLD_REV_FALLBACK = "6e58356b83d5b4e7cd0bd1f230fb92842085065e"


class _Report:
    """The transcript: one line per thing that happened, PASS/FAIL per check."""

    def __init__(self, echo: bool = True) -> None:
        self.lines: list[str] = []
        self.checks: dict[str, bool] = {}
        self.echo = echo

    def _add(self, line: str) -> None:
        self.lines.append(line)
        if self.echo:              # a rehearsal that hangs shows where
            print(line, flush=True)

    def say(self, text: str) -> None:
        self._add(text)

    def step(self, n: int, total: int, text: str) -> None:
        self._add(f"[{n}/{total}] {text}")

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks[name] = ok
        line = f"{'PASS' if ok else 'FAIL'}  {name}"
        if detail:
            line += f" ({detail})"
        self._add(line)
        return ok


def _run(cmd: list, env: dict, cwd: str | None = None,
         timeout: float = 900.0) -> tuple:
    """Run it to a file, not a pipe.

    On a rehearsal box the installer starts the agent in the background, and a
    child that keeps the write end of a capture pipe open makes subprocess.run
    wait for a process that is meant to outlive it. A file cannot be held open
    that way.
    """
    with tempfile.TemporaryFile("w+") as f:
        # A MISSING PROGRAM IS A RESULT, NOT A CRASH (main 12-19). After an
        # install that stopped early there is no prefix, and the next step's
        # cwd or interpreter is not there: subprocess raised FileNotFoundError
        # out of the rehearsal, so the report it had built was lost and the
        # test said only "No such file or directory". Return it as a failed
        # command, and the check that ran it says what was missing.
        try:
            p = subprocess.run(cmd, env=env, cwd=cwd, stdout=f,
                               stderr=subprocess.STDOUT, timeout=timeout)
        except OSError as exc:
            return 127, f"could not run {cmd[0]}: {exc}"
        f.seek(0)
        out = f.read()
    # AN INSTALL LAUNCHES AN AGENT THIS RUN OWNS (main 12-17): note the pid it
    # started, with its start time, so the cleanup can tell that instance from
    # a recycled pid. Every install step goes through here, so the record
    # cannot be forgotten at a call site.
    if cmd and cmd[0] == "bash" and str(cmd[1]).endswith("install.sh"):
        root = (env or {}).get("STICK_ROOT")
        if root:
            _note_started(os.path.join(root, "var/lib/stick/data"))
    return p.returncode, out



# THE INSTALL'S POST-SOAK CHECK, SAID AS ITSELF (main 12-17). install.sh's
# soak_check returns 1 from exactly two places, both about liveness after the
# soak - "it is gone Ns after it started" and "it answered at boot and not Ns
# later, so it has wedged" - and everything else returns 0, including a health
# read that exits non-zero while the agent is up with its store open. The
# rehearsal used to read that exit code as "the upgrade finished", so a liveness
# failure was reported as a failed upgrade while every later check read a tree
# the upgrade had updated correctly. It is its own check now, and the install's
# own words are carried into the report instead of being dropped.
_SOAK_LINES = (
    r"it is gone \d+s after it started[^\n]*",
    r"it answered at boot and not \d+s later[^\n]*",
    r"still answering \d+s after it started[^\n]*",
)
# STICK_SOAK_SECONDS=0 makes install.sh print "soak skipped (...)" and return 0
# without waiting: there was no soak, so there is nothing to judge and no line
# of the three above. That is None, not a failure - and every caller has to
# agree about it, or two paths judge the same install differently.
_SOAK_SKIPPED = re.compile(r"soak skipped[^\n]*")


def _soak_verdict(out: str) -> tuple:
    """(ok, the install's own line). ok is None when it printed none of them."""
    for pat in _SOAK_LINES:
        m = re.search(pat, out or "")
        if m:
            line = m.group(0).strip()
            return (line.startswith("still answering"), line)
    m = _SOAK_SKIPPED.search(out or "")
    if m:
        return (None, m.group(0).strip())
    return (None, "the install printed no post-soak line")


def _install_tail(rep, out: str, limit: int = 15) -> None:
    """The install's own output, kept in the report.

    A rehearsal that swallows it cannot be diagnosed from its log: the gate
    grepped both captured logs for the post-soak line and found nothing,
    because nothing was kept. The next failure of this kind costs a re-run
    unless this stays."""
    lines = [ln for ln in (out or "").splitlines() if ln.strip()]
    if not lines:
        rep.say("        install output: (empty)")
        return
    rep.say(f"        install output, last {min(limit, len(lines))} lines:")
    for ln in lines[-limit:]:
        rep.say("        | " + ln[:200])


def _source() -> tuple:
    """The checkout being rehearsed, and the revision the clone will hold.

    A DETACHED CHECKOUT HAS NO BRANCH NAME (12-19). `rev-parse --abbrev-ref`
    answers the literal word HEAD there, and this function handed that word to
    install.sh as STICK_BRANCH. The installer asked the remote for a head of
    that name, found none, and died at `git clone --branch HEAD` with exit
    128 before the venv existed - so every rehearsal failed in this fixture
    rather than in the thing it exists to check, and all three tests in
    test_deploy_rehearsal.py stopped at the clone without reaching one of
    their assertions on the 12-19 sweep.

    install.sh already answers this for a caller that leaves STICK_BRANCH
    unset: it falls back to the commit (main 12-17). The rehearsal states its
    answer explicitly, so that fallback never ran. A gated tree is a detached
    merge commit, a rollback leaves one behind, and the installer now lands
    every branch deploy detached on purpose (12-19), so the shape that most
    needs rehearsing was the shape that could not. The commit is the revision
    to rehearse: it is exact, and the installer takes a sha as readily as a
    branch name.
    """
    here = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    head = subprocess.run(["git", "-C", here, "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    branch = subprocess.run(["git", "-C", here, "rev-parse", "--abbrev-ref",
                             "HEAD"], capture_output=True, text=True).stdout
    branch = branch.strip()
    if not branch or branch == "HEAD":
        branch = head or "main"
    dirty = subprocess.run(["git", "-C", here, "status", "--porcelain"],
                           capture_output=True, text=True).stdout
    return here, branch, head, bool(dirty.strip())


def _wait_for(log_path: str, needle: str, proc, deadline: float) -> bool:
    while time.time() < deadline:
        try:
            with open(log_path, errors="replace") as f:
                if needle in f.read():
                    return True
        except OSError:
            pass
        if proc.poll() is not None:
            return False
        time.sleep(0.2)
    return False


def _health(py: str, cfg: str, prefix: str, env: dict) -> dict:
    # `-m solus` and not `-m stick`: an install of a revision from before the
    # rename (12-22) has only the solus package, and the new tree keeps solus
    # as a name for stick, so this one command runs on both.
    rc, out = _run([py, "-m", "solus", "--health", cfg, "--json"], env,
                   cwd=os.path.join(prefix, "backend"), timeout=120)
    try:
        return json.loads(out[out.index("{"):])
    except (ValueError, IndexError):
        return {"ok": False, "problems": [out[-600:]], "process": {}}


def _start(py: str, prefix: str, cfg: str, env: dict, log: str):
    """Start the agent exactly as the unit does: same cwd, same command."""
    out = open(log, "a")
    proc = subprocess.Popen([py, "-m", "solus", cfg],
                            cwd=os.path.join(prefix, "backend"), env=env,
                            stdout=out, stderr=subprocess.STDOUT,
                            start_new_session=True)
    proc._rehearsal_log = out       # closed when it is stopped
    return proc


def _stop(proc) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    log = getattr(proc, "_rehearsal_log", None)
    if log is not None:
        log.close()


def _named(data_dir: str, stem: str, ext: str) -> str:
    """stick.<ext> in the data dir, or solus.<ext> where only the old one is.

    An install from before the move to Stick (12-23) writes solus.pid and
    solus.db; the rehearsals install such a revision first and read it."""
    new = os.path.join(data_dir, f"stick.{ext}")
    old = os.path.join(data_dir, f"solus.{ext}")
    return old if not os.path.exists(new) and os.path.exists(old) else new


def _pid(data_dir: str):
    try:
        with open(_named(data_dir, "stick", "pid")) as f:
            return int(f.read().strip() or 0) or None
    except (OSError, ValueError):
        return None


def _is_stick(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read()
            return b"stick" in cmd or b"solus" in cmd
    except OSError:
        return False


def _stop_pid(datadir: str, timeout: float = 25.0):
    """Stop the process the installer started, by the pid it wrote itself."""
    pid = _pid(datadir)
    if not pid or not _is_stick(pid):
        return None
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return pid
    deadline = time.time() + timeout
    while time.time() < deadline:
        # A ZOMBIE IS NOT ALIVE (main 12-17): os.kill(pid, 0) succeeds for a
        # process that has died and not been reaped - which is exactly the pid
        # this function just killed when it is our own child - so the wait ran
        # the full timeout and then SIGKILLed a corpse. The question is
        # whether the agent is still there, and _is_solus asks that.
        if not _is_stick(pid):
            return pid
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    return pid


def _survivors(datadirs):
    """The data dirs whose stick.pid still names a running agent."""
    out = []
    for datadir in datadirs:
        if not datadir or not os.path.isdir(datadir):
            continue
        pid = _pid(datadir) or 0
        if pid and _is_stick(int(pid)):
            out.append(datadir)
    return out


#: pid -> the start time we saw when THIS run started it. A cleanup may only
#: signal a pid it owns (main 12-17): a recycled pid whose cmdline happens to
#: contain "solus" is unlikely, and a cleanup that can kill something it did
#: not start is the wrong property to ship.
_STARTED: dict = {}


def _proc_start(pid: int):
    """The process's start time, /proc/<pid>/stat field 22, or None."""
    try:
        with open(f"/proc/{int(pid)}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return fields[19]           # field 22 overall, 20th after the comm
    except (OSError, IndexError, ValueError):
        return None


def _note_started(datadir: str) -> None:
    """Record the pid an install just started, with its start time."""
    pid = _pid(datadir) or 0
    if not pid:
        return
    if not _is_stick(int(pid)):
        return
    st = _proc_start(int(pid))
    if st is not None:
        _STARTED[int(pid)] = st


def _stop_datadirs(datadirs, wait_s: float = 15.0):
    """Stop what each data dir's pid names and wait for those pids to be gone.

    Used on BOTH arms of a rehearsal's cleanup (main 12-17): the keep arm used
    to skip the stop entirely, so a --keep run exited leaving the installer's
    instance alive on a temp data dir - the same orphan this cleanup exists to
    prevent, reintroduced on the other branch. Returns the survivors."""
    for datadir in datadirs:
        if not (datadir and os.path.isdir(datadir)):
            continue
        pid = _pid(datadir) or 0
        want = _STARTED.get(int(pid)) if pid else None
        if not pid or want is None or _proc_start(int(pid)) != want:
            # NOT OURS TO KILL: no record of starting it, or the pid now names
            # a different process than the one this run started
            continue
        _stop_pid(datadir)
    deadline = time.time() + max(0.0, wait_s)
    while time.time() < deadline:
        if not _survivors(datadirs):
            return []
        time.sleep(0.1)
    return _survivors(datadirs)


def _remove_root(root: str, datadirs=(), wait_s: float = 15.0) -> bool:
    """Remove a rehearsal root only once nothing is still running in it.

    A REHEARSAL THAT REMOVES ITS OWN ROOT UNDER A LIVE INSTANCE (main 12-17):
    the cleanup used to be a bare rmtree after stopping the processes it had
    handles for. The installer starts the agent itself and keeps no handle, so
    an instance could survive that stop, and removing its data dir left it
    running on deleted fds - measured on the box: five deleted fds, the
    process still going, every write after that lost. Same shape as the
    orphan that made his box deaf, produced by nothing but our own cleanup.
    So: stop what the data dirs say is running, wait for those pids to be
    gone, and if one survives KEEP the root and say why rather than deleting
    the ground under it.
    """
    survivors = _stop_datadirs(datadirs, wait_s)
    if survivors:
        print("rehearsal: keeping the root - a process is still running in "
              + ", ".join(survivors) + "; removing it would leave that "
              "process writing to files nobody can see")
        return False
    shutil.rmtree(root, ignore_errors=True)
    # REMOVED, NOT TRIED (main 12-17): ignore_errors swallows a failed rmtree,
    # so returning True regardless told the caller nothing. The answer is the
    # filesystem's, not the attempt's.
    return not os.path.exists(root)


def _messages(datadir: str) -> list:
    """Every stored message, oldest first, as (id, role, content).

    THE ID IS PART OF THE ROW (main 12-21, #398). The reboot check compared
    row COUNTS before and after the restart, and this table is not only the
    conversation: the app writes its own boot lines into it (on a fresh
    install the backup notice is row 1). A boot that says something new then
    changed the count with nothing lost, and the check called that data loss.
    Rows are compared by id and content now, so a line added after the reboot
    is not a loss and a line that is gone is named.
    """
    path = os.path.join(datadir, "stick.db")
    if not os.path.exists(path):
        return []
    conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT id, role, content FROM messages ORDER BY id").fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()


class _NoConfig(Exception):
    """The installed config is not there, so the rehearsal cannot go on."""


def _stub_config(cfg: str, out_path: str, base_url: str) -> bool:
    """A copy of the installed config whose first provider is the model stub.

    Everything else is carried across unchanged: paths, telegram, limits. A
    rehearsal box has no provider key, so the one thing it cannot use is the
    real provider URL.
    """
    import yaml
    try:
        with open(cfg) as f:
            doc = yaml.safe_load(f) or {}
    except OSError as exc:
        # THE INSTALL FAILED BEFORE IT WROTE A CONFIG (gate 3, 12-17): calling
        # this unguarded turned a rehearsal of a broken install into a
        # traceback, so the log said FileNotFoundError instead of why the
        # install stopped. A missing config is a failed check with the path.
        raise _NoConfig(f"{cfg} ({exc.strerror or exc})") from exc
    provs = doc.get("providers") or []
    if not provs:
        return False
    provs[0]["base_url"] = base_url
    provs[0]["api_key_env"] = "STICK_REHEARSAL_KEY"
    for key in ("rpm", "timeout", "first_byte_timeout"):
        provs[0].pop(key, None)
    doc["providers"] = provs[:1]
    with open(out_path, "w") as f:
        yaml.safe_dump(doc, f, sort_keys=False)
    return True


def _fast_python(tmp: str, env: dict) -> str:
    """Make `python3` in the install's PATH the interpreter running this.

    THE FAST VENV IS THIS INTERPRETER, NOT WHATEVER PATH FINDS (main 12-19).
    STICK_TEST_FAST has install.sh link the prefix's venv/bin/python to
    `command -v python3`. Run from a venv, that found the system python3 (or a
    venv python3, which a symlink does not keep its venv for), so the installed
    agent ran on another interpreter's packages: it worked only where the
    system python3 happened to have requirements.txt installed, and otherwise
    died at its first import while the tests' own importorskip had passed in
    the venv. A wrapper that execs sys.executable keeps the venv, because the
    venv's own path is what runs. Returns the interpreter, for the report.
    """
    d = os.path.join(tmp, "fast-python")
    os.makedirs(d, exist_ok=True)
    shim = os.path.join(d, "python3")
    with open(shim, "w") as f:
        f.write("#!/bin/sh\nexec " + shlex.quote(sys.executable)
                + ' "$@"\n')
    os.chmod(shim, 0o755)
    env["PATH"] = d + os.pathsep + env.get("PATH", os.defpath)
    return sys.executable


def old_rev(src: str | None = None) -> str | None:
    """The commit the rehearsals install first, or None when this box cannot
    name one.

    THE REF FIRST, THE SHA ONLY AS A FALLBACK (main 12-21). A tag is cut at a
    commit and a clone carries it, so a rewrite that orphans a sha cannot
    orphan the ref with it. The sha is here for the box that has the commit and
    no tag - an old clone, or a fetch that brought no tags - because skipping a
    rehearsal that could have run is the other half of the same defect.
    """
    src = src or _source()[0]
    for want in (OLD_REV_REF, OLD_REV_FALLBACK):
        r = subprocess.run(["git", "-C", src, "rev-parse", "--verify",
                            "--quiet", want + "^{commit}"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


def old_rev_needs(src: str | None = None) -> list:
    """What this box lacks to install the old revision, in words; empty when
    nothing.

    THE OLD REVISION'S NEEDS, SAID BEFORE IT IS INSTALLED (main 12-19). One
    thing stopped the upgrade and rollback rehearsals on a box that was not
    broken, and it read as an install defect: a shallow clone does not have the
    old revision, and `git branch` failing on it was ignored, so the install
    died later at `git clone --branch rehearsal-old` with "Remote branch
    rehearsal-old not found". That is still checked here.

    WHAT IT SAYS WHEN THE PIN IS MISSING IS THE REF (main 12-21). This used to
    print the sha, and the sha was 64f80c7, which had been orphaned by a
    rewrite: the sentence named a number nobody could fetch, on two tests that
    then skipped and were counted as passing (#490). `rehearsal-old` is a name
    a person can act on.

    BUBBLEWRAP IS NOT ONE OF ITS NEEDS (12-19, measured). The old revision does
    refuse to start when STICK_REQUIRE_SANDBOX is in its environment and
    bubblewrap is absent - its __main__ raises SystemExit for exactly that -
    but in a rehearsal the variable never reaches it: install.sh writes the
    flag into /etc/stick/stick.env and only sources that file on the start path
    guarded by STICK_NO_SYSTEMD != 1, which a rehearsal never takes, and the
    agent is started by _start() with the rehearsal's own env, which carries no
    flag. Measured with bubblewrap hidden from PATH: run_upgrade_rehearsal is
    ok with 22 of 22 checks. So a box without bubblewrap can run both
    rehearsals, and skipping them there hid a passing run.
    """
    src = src or _source()[0]
    out = []
    shallow = subprocess.run(["git", "-C", src, "rev-parse",
                              "--is-shallow-repository"],
                             capture_output=True, text=True).stdout.strip()
    rev = old_rev(src)
    if rev is None:
        out.append(f"the ref {OLD_REV_REF} is not in {src}"
                   + (" (a shallow clone: `git fetch --unshallow`, or"
                      f" `git fetch origin tag {OLD_REV_REF}`)"
                      if shallow == "true" else
                      f" (`git fetch origin tag {OLD_REV_REF}` brings it)"))
        return out
    # IN A SHALLOW CLONE THE OBJECT CAN BE HERE AND STILL NOT TRAVEL (12-19).
    # A deepen or a fetch by sha leaves the commit in the object store behind
    # the shallow boundary; cat-file finds it, but `git clone --bare` of this
    # repo copies only what HEAD's cut history reaches, so _fixture_origin then
    # failed at "not a valid branch point". Bubblewrap's skip used to hide
    # this. In a shallow clone the revision counts only when HEAD reaches it.
    if shallow == "true":
        r = subprocess.run(["git", "-C", src, "merge-base", "--is-ancestor",
                            rev, "HEAD"], capture_output=True)
        if r.returncode != 0:
            out.append(f"the ref {OLD_REV_REF} ({rev[:7]}) is in {src} but a"
                       " shallow clone will not carry it (`git fetch"
                       " --unshallow`)")
    return out


def run_rehearsal(fast_venv: bool = False, keep: bool = False,
                  timeout: float = 600.0, soak: float = 120.0,
                  hang: float = 0.0) -> dict:
    """soak: seconds of uptime the service must still be answering after.
    hang: 0 (the default) makes the stub's next poll accept the connection
    and never answer at all; a number makes it silent that long instead."""
    rep = _Report()
    src, branch, head, dirty = _source()
    tg = smoke.TelegramStub(initial=False)
    model = smoke.ModelStub()
    tmp = tempfile.mkdtemp(prefix="solus-rehearsal-")
    root = os.path.join(tmp, "root")
    os.makedirs(root)                      # empty: this box has never had it
    prefix = os.path.join(root, "opt/stick")
    etc = os.path.join(root, "etc/stick")
    data = os.path.join(root, "var/lib/stick")
    datadir = os.path.join(data, "data")
    cfg = os.path.join(etc, "config.yaml")
    cfg_stub = os.path.join(etc, "config.rehearsal.yaml")
    envfile = os.path.join(etc, "stick.env")
    py = os.path.join(prefix, "venv", "bin", "python")
    log1 = os.path.join(tmp, "agent-1.log")
    log2 = os.path.join(tmp, "agent-2.log")
    log3 = os.path.join(tmp, "agent-3.log")
    procs: list = []
    try:
        rep.say(f"source: {src}")
        rep.say(f"        ref {branch}, head {head[:7]}"
                + (", working tree dirty (a clone carries commits only, so "
                   "uncommitted changes are not rehearsed)" if dirty else ""))
        rep.say(f"root:   {root}")
        rep.say("        empty before this run: nothing of Stick is here")
        env = dict(os.environ)
        env.update({
            "STICK_ROOT": root, "STICK_REPO": src, "STICK_BRANCH": branch,
            "STICK_NO_SYSTEMD": "1",          # no systemd on a rehearsal box
            "STICK_TG_TOKEN": FAKE_TOKEN,
            "STICK_TG_USER_ID": str(OWNER_ID),
            "STICK_TG_API": tg.url,           # the Bot API stub
            "NVIDIA_API_KEY": REHEARSAL_KEY,  # so the preflight has a key
            "STICK_REHEARSAL_KEY": REHEARSAL_KEY,
            "PYTHONUNBUFFERED": "1",
        })
        if fast_venv:
            env["STICK_TEST_FAST"] = "1"
            rep.say(f"        venv: {_fast_python(tmp, env)} (fast run: no "
                    "venv is built, so requirements.txt must already be "
                    "installed for it; a real deploy builds the venv)")

        # ---------------------------------------------------- 1. the install
        rep.step(1, 7, "install from nothing")
        rc, out = _run(["bash", os.path.join(src, "deploy", "install.sh")],
                       env, timeout=timeout)
        rep.say(f"        install.sh exit {rc}")
        if rc != 0:
            _install_tail(rep, out)
        for line in out.splitlines():
            if line.startswith("  ") or line.startswith("["):
                rep.say("        " + line.strip())
        rep.check("install.sh finished clean", rc == 0,
                  f"exit {rc}" if rc else "9 steps")
        rep.check("the start reached \"stick up\"", "stick up" in out,
                  "the process polled" if "stick up" in out
                  else "no poll in the install output")
        rep.check("the bot token was never printed",
                  FAKE_TOKEN not in out,
                  "not in the install output" if FAKE_TOKEN not in out
                  else "IT IS IN THE OUTPUT")

        # ------------------------------------------- 2. what it put where
        rep.step(2, 7, "what it put where")
        rep.check("code in the prefix", os.path.exists(
            os.path.join(prefix, "VERSION")), prefix)
        imp = _run([py, "-c", "import stick, yaml, httpx; print(stick.__file__)"],
                   env, timeout=120)
        rep.check("the venv imports the package", imp[0] == 0,
                  imp[1].strip().splitlines()[-1] if imp[1].strip() else "")
        mode_cfg = (os.stat(cfg).st_mode & 0o777) if os.path.exists(cfg) else 0
        text = open(cfg).read() if os.path.exists(cfg) else ""
        rep.check("config written for a VPS", mode_cfg == 0o640
                  and f"allowed_users: [{OWNER_ID}]" in text
                  and f"data: {datadir}" in text, f"{oct(mode_cfg)}, {cfg}")
        mode_env = (os.stat(envfile).st_mode & 0o777) \
            if os.path.exists(envfile) else 0
        env_text = open(envfile).read() if os.path.exists(envfile) else ""
        rep.check("keys in a 0600 env file, not the config", mode_env == 0o600
                  and "STICK_TG_TOKEN=" in env_text
                  and "NVIDIA_API_KEY=" in env_text and FAKE_TOKEN not in text,
                  f"{oct(mode_env)}, {envfile}")
        unit = os.path.join(root, "etc/systemd/system/stick.service")
        unit_text = open(unit).read() if os.path.exists(unit) else ""
        rep.check("unit: restarts always, starts on boot, not root, "
                  "preflight first",
                  all(s in unit_text for s in
                      ("Restart=always", "WantedBy=multi-user.target",
                       "User=solus", "ExecStartPre=", "--check")), unit)
        ctl = os.path.join(root, "usr/local/bin/stick-ctl")
        ctl_text = open(ctl).read() if os.path.exists(ctl) else ""
        rep.check("operator command installed with its modes",
                  os.path.exists(ctl) and os.access(ctl, os.X_OK)
                  and all(m in ctl_text for m in
                          ("health", "report", "backups", "smoke")), ctl)
        rep.check("log rotation installed", os.path.exists(
            os.path.join(root, "etc/logrotate.d/stick")))

        # --------------------------------- 3. preflight, start, health
        rep.step(3, 7, "preflight, start, health (what systemd runs)")
        h = _health(py, cfg, prefix, env)
        rep.check("health says the process is up", h.get("ok") is True,
                  "; ".join(h.get("problems") or []) or "status ok")
        rep.check("it holds the data-dir lock with a live pid",
                  (h.get("process") or {}).get("state") == "up"
                  and bool((h.get("process") or {}).get("pid")),
                  f"pid {(h.get('process') or {}).get('pid')}")
        rep.check("the store opens", (h.get("store") or {}).get("ok") is True,
                  str((h.get("store") or {}).get("error", "")))
        first_pid = (h.get("process") or {}).get("pid")
        # the installer left its process running; the rehearsal starts its own
        # from here, so this one goes (a second process cannot take the lock)
        stopped = _stop_pid(datadir)
        rep.say(f"        stopped the installer's process (pid {stopped}) so "
                "the rehearsal can start it itself")

        # -------------------------------------------------- 4. first answer
        rep.step(4, 7, "a message in, an answer out")
        try:
            ok = _stub_config(cfg, cfg_stub, model.url)
            _why = ("a copy of the installed config with provider 1 pointed "
                    "at the stub; paths, telegram and limits unchanged")
        except _NoConfig as exc:
            ok, _why = False, f"no config to run against: {exc}"
        rep.check("the first answer runs against the model stub", ok, _why)
        for proc in procs:
            _stop(proc)
        procs.clear()
        child_env = dict(env)
        child_env["STICK_TG_API"] = tg.url
        proc = _start(py, prefix, cfg_stub, child_env, log1)
        procs.append(proc)
        up = _wait_for(log1, "stick up", proc, time.time() + 90)
        rep.check("it came up on the installed config", up,
                  log1 if up else f"{log1}, exit {proc.poll()}")
        # THE DIGEST IS TAKEN OUT OF THIS RUN BEFORE IT CAN LAND IN IT
        # (12-20). It fires once a day on Sundays, so leaving it in makes the
        # whole rehearsal depend on the weekday - it was the first message
        # after a push, and it can add a row between the two counts the reboot
        # check compares. A check rather than a silent write: a pin that fails
        # has to be visible, or the day quietly matters again.
        rep.check("the spend digest is pinned off for this run",
                  _pin_weekly_digest(datadir))
        n_sent = len(tg.sent)          # the boot line is not an answer
        tg.push(smoke.STRANGER_ID, "hello")
        tg.push(OWNER_ID, "ping")
        reply = _wait_reply(tg, proc, deadline=time.time() + 120,
                            after=n_sent, what="an answer to 'ping'",
                            expect=smoke.REPLY)
        rep.check("the owner's message got an answer",
                  reply is not None and smoke.REPLY.lower()[:20]
                  in (reply or "").lower(), (reply or "")[:120])
        rep.check("the model was called", model.requests > 0,
                  f"{model.requests} request(s)")
        rep.check("the stranger got nothing",
                  not any(cid == smoke.STRANGER_ID for cid, _ in tg.sent))
        before = _messages(datadir)
        rep.check("the exchange is in the store", len(before) >= 2,
                  f"{len(before)} rows in messages")
        # THE APP'S OWN VIEW, not only our push: a stub can answer the message
        # that was already queued and then never complete another poll, which
        # the message count cannot see. agent._note_poll stamps the last
        # completed round-trip, so a stopped poller is a number that stops.
        age = _poll_age(datadir)
        rep.check("the app records its own poll age",
                  age is not None and age <= POLL_AGE_LIMIT_S,
                  "no tg_last_poll stamp" if age is None else f"{age:.1f}s")
        stamp1 = _poll_stamp(datadir)
        rep.say("        waiting up to "
                f"{POLL_STAMP_WAIT_S:.0f}s for the next poll stamp")
        round_trip, busy, why = _poll_round_trip(datadir, log1, stamp1)
        rep.check("a new poll round-trip is stamped inside the app's own "
                  "stall limit", round_trip, why)
        rep.check("the poll age is still inside the limit",
                  _poll_age_ok(datadir) or busy,
                  f"{_poll_age(datadir)}"
                  + (" (a turn was in flight)" if busy else ""))

        # ------------------------------------ 5. a hang, and the soak
        rep.step(5, 7, "a poll that never answers, and two minutes of uptime")
        n_sent = len(tg.sent)
        tg.hang_next(hang)
        tg.push(OWNER_ID, "still there?")
        started = time.time()
        # the deadline is longer than the client's own 45s read timeout: if
        # that timeout is missing, nothing arrives and this fails
        reply = _wait_reply(tg, proc, deadline=time.time() + (hang or 0) + 150,
                            after=n_sent,
                            what="an answer to a message pushed while a poll "
                                 "was hanging",
                            expect=smoke.REPLY)
        rep.check("a message pushed while a poll was hanging still gets an "
                  "answer",
                  reply is not None and smoke.REPLY.lower()[:20]
                  in (reply or "").lower(),
                  f"{time.time() - started:.0f}s, "
                  f"{tg.wait_note or (reply or '')[:80]}")
        rep.check("the poll that hung was really served", tg.hangs >= 1,
                  f"{tg.hangs} hung poll(s)")
        h3 = _health(py, cfg_stub, prefix, child_env)
        rep.check("health is up while the channel was hanging",
                  h3.get("ok") is True,
                  f"ok={h3.get('ok')} "
                  f"err={str(h3.get('error') or '')[:80]}")
        # THE SOAK: three deploys tonight started, looked healthy to systemd
        # and to the health check, and then stopped answering. Nothing here
        # asserted that a booted service is still answering a couple of
        # minutes later, so they passed every check and failed on his box.
        left = soak - (time.time() - started)
        if left > 0:
            rep.say(f"        waiting {left:.0f}s to reach {soak:.0f}s "
                    "of uptime")
            time.sleep(left)
        n_sent = len(tg.sent)
        tg.push(OWNER_ID, "still up?")
        late = _wait_reply(tg, proc, deadline=time.time() + 120,
                           after=n_sent, what="an answer after the soak",
                           expect=smoke.REPLY)
        rep.check(f"still answering after {soak:.0f}s up",
                  late is not None and smoke.REPLY.lower()[:20]
                  in (late or "").lower(), (late or "")[:80])
        rep.check("health is still up after the soak",
                  _health(py, cfg_stub, prefix, child_env).get("ok") is True)
        # THE APP'S OWN VIEW, beside the soak: a stub can answer the message
        # that was already queued and then never complete another poll, which
        # the message count above cannot see. agent._note_poll stamps the last
        # completed round-trip, so a stopped poller is a number that stops.
        age = _poll_age(datadir)
        rep.check("the app records its own poll age",
                  age is not None and age <= POLL_AGE_LIMIT_S,
                  "no tg_last_poll stamp" if age is None else f"{age:.1f}s")
        stamp1 = _poll_stamp(datadir)
        rep.say("        waiting up to "
                f"{POLL_STAMP_WAIT_S:.0f}s for the next poll stamp")
        round_trip, busy, why = _poll_round_trip(datadir, log1, stamp1)
        rep.check("a new poll round-trip is stamped inside the app's own "
                  "stall limit", round_trip, why)
        rep.check("the poll age is still inside the limit",
                  _poll_age_ok(datadir) or busy,
                  f"{_poll_age(datadir)}"
                  + (" (a turn was in flight)" if busy else ""))
        # the two messages above added rows, so the rows the reboot has to
        # keep start from here, not from the first exchange
        before = _messages(datadir)

        # ------------------------------------------------------ 6. reboot
        rep.step(6, 7, "a reboot: the process dies, the box comes back")
        _stop(proc)
        procs.clear()
        rep.say(f"        killed pid {first_pid} the way a reboot does")
        proc = _start(py, prefix, cfg_stub, child_env, log2)
        procs.append(proc)
        up = _wait_for(log2, "stick up", proc, time.time() + 90)
        rep.check("it came back up", up, log2)
        h2 = _health(py, cfg_stub, prefix, child_env)
        new_pid = (h2.get("process") or {}).get("pid")
        rep.check("health is up again, on a new pid",
                  h2.get("ok") is True and new_pid and new_pid != first_pid,
                  f"pid {first_pid} -> {new_pid}")

        # ---------------------------------------- 7. nothing was lost
        rep.step(7, 7, "what it knew before the reboot, it still knows")
        after = _messages(datadir)
        survived, why = _survival(before, after)
        rep.check("the first answer survived the restart", survived, why)
        n_sent = len(tg.sent)
        n_model = model.requests
        tg.push(OWNER_ID, "ping again")
        # THIS ONE KEEPS THE LOOSE READING ON PURPOSE (12-20, sweep): its
        # check needs a new send AND a new model request, so a boot line on
        # its own cannot pass it.
        second = _wait_reply(tg, proc, deadline=time.time() + 120,
                             after=n_sent,
                             what="an answer to the message after the reboot")
        rep.check("a second message after the restart is answered too",
                  second is not None and len(tg.sent) > n_sent
                  and model.requests > n_model, (second or "")[:120])
        rep.check("health still ok at the end", _health(
            py, cfg_stub, prefix, child_env).get("ok") is True)
    finally:
        for proc in procs:
            _stop(proc)
        tg.stop()
        model.stop()
        survivors = _stop_datadirs((datadir,))
        if keep or survivors:
            rep.say(f"kept: {tmp}"
                    + (" - a process was still running in it" if survivors
                       else ""))
        elif not _remove_root(tmp, ()):
            rep.say(f"kept: {tmp} - its files could not be removed")
    ok = all(rep.checks.values())
    return {"ok": ok, "checks": rep.checks, "lines": rep.lines}


def _wait_reply(tg, proc, deadline: float, after: int = 0,
                what: str = "an answer", expect: str | None = None):
    """Wait for a reply, bounded, and leave a note saying what was missing.

    THE ANSWER, NOT THE FIRST MESSAGE (12-20). This returned the first message
    that arrived after the mark, so "did the message he pushed get an answer"
    was really "was the next thing sent the answer". On a Sunday it is not: a
    freshly booted app's nightly catch-up sends the weekly spend digest, which
    is not a reply to anything, and it arrived 11s into the check while the
    answer - a turn that has to wait for the hung poll's own read timeout -
    came at 50s. The check read the digest and failed, and the answer it was
    asking about had not even been sent yet.

    `expect` is the text the caller is waiting for. When it is given, a
    message that does not carry it is not the reply: the wait keeps looking,
    and if the deadline passes the note names what did arrive, so an answer
    that never came reads differently from one that came late behind
    something else.

    A BOUNDED WAIT THAT SAYS WHAT IT WAITED FOR (main 12-18). This returned
    None at the deadline and every caller printed "(150s, '')" - the elapsed
    time and nothing about the question, so a rehearsal that failed here could
    not say whether the agent was silent, dead, or never sent the message at
    all. The note is on the stub for the caller to print; the wait itself never
    runs past its deadline.
    """
    started = time.time()
    arrived: list[str] = []
    while time.time() < deadline:
        with tg._lock:
            sent = list(tg.sent)
        for i, (_cid, text) in enumerate(sent[after:]):
            if i >= len(arrived):
                arrived.append(text)
            if expect is None:
                return text
            if expect.lower()[:20] in (text or "").lower():
                return text
        if proc.poll() is not None:
            tg.wait_note = (f"no {what}: the agent exited with "
                            f"{proc.returncode} after "
                            f"{time.time() - started:.0f}s")
            return None
        time.sleep(0.2)
    instead = ("; it sent instead: "
               + " | ".join((t or "")[:60] for t in arrived[-3:])
               if arrived else "")
    tg.wait_note = (f"no {what} within {time.time() - started:.0f}s; "
                    f"the agent was still running{instead}")
    return None


def main(fast_venv: bool = False, keep: bool = False, soak: float = 120.0,
         hang: float = 0.0) -> int:
    result = run_rehearsal(fast_venv=fast_venv, keep=keep, soak=soak,
                           hang=hang)
    passed = sum(1 for v in result["checks"].values() if v)
    total = len(result["checks"])
    if result["ok"]:
        print(f"\nrehearsal passed: {passed}/{total} checks, deploy -> "
              "first answer -> a hung poll -> two minutes up -> reboot -> "
              "still answered")
        return 0
    print(f"\nrehearsal FAILED: {passed}/{total} checks passed")
    return 1


# --------------------------------------------------------------- upgrading
def _git(cwd: str, *args: str, env: dict | None = None) -> tuple:
    return _run(["git", "-C", cwd] + list(args), env or dict(os.environ),
                timeout=120)


def _fixture_origin(tmp: str, src: str, old_rev: str, new_rev: str,
                    env: dict) -> tuple:
    """A bare origin with two revisions of the real code on it.

    `rehearsal-old` is a revision that is really there, so the first install is
    a real install of real code. `rehearsal-new` is this checkout plus one
    release commit (VERSION and its CHANGELOG entry), because what an upgrade
    has to say is what a release says, and the repo carries one release so far.
    """
    bare = os.path.join(tmp, "origin.git")
    rc, out = _run(["git", "clone", "--bare", "--quiet", src, bare], env)
    if rc != 0:
        raise RuntimeError("could not make the origin: " + out[-400:])
    # THE OLD BRANCH IS CHECKED, NOT ASSUMED (main 12-19): its failure was
    # ignored, and the install then died at `git clone --branch rehearsal-old`
    # with "Remote branch rehearsal-old not found", which reads as an install
    # defect. Say which revision is missing, here.
    rc, out = _git(bare, "branch", "rehearsal-old", old_rev)
    if rc != 0:
        raise RuntimeError(f"the revision {old_rev} (the ref {OLD_REV_REF}) is"
                           f" not in {src}, so there is no old side to install"
                           " (a shallow clone? `git fetch --unshallow`): "
                           + out.strip()[-300:])
    work = os.path.join(tmp, "work")
    _run(["git", "clone", "--quiet", bare, work], env)
    _git(work, "checkout", "--quiet", "--detach", new_rev)
    with open(os.path.join(work, "VERSION"), "w") as f:
        f.write("1.1.0\n")
    changelog = os.path.join(work, "CHANGELOG.md")
    body = open(changelog).read() if os.path.exists(changelog) else "# What changed\n"
    head, _, rest = body.partition("\n## ")
    entry = ("\n## 1.1.0 - " + time.strftime("%Y-%m-%d") + "\n\n"
             "**What changed**\n\n"
             "- The deploy rehearses itself: install, first answer, a restart,\n"
             "  and a shell that runs as its own user.\n")
    with open(changelog, "w") as f:
        f.write(head + entry + ("\n## " + rest if rest else ""))
    for f in ("VERSION", "CHANGELOG.md"):
        _git(work, "add", f)
    rc, out = _run(["git", "-C", work, "-c", "user.name=Rehearsal",
                    "-c", "user.email=rehearsal@example.invalid", "commit",
                    "-qm", "release: 1.1.0"], env)
    if rc != 0:
        raise RuntimeError("could not make the release commit: " + out[-400:])
    _git(work, "push", "--quiet", "origin", "HEAD:refs/heads/rehearsal-new")
    return bare, "rehearsal-old", "rehearsal-new"


#: How stale the app's own poll stamp may be, and how long the rehearsal waits
#: for a fresh one, before it calls the poller stopped.
#:
#: THE PRODUCT'S OWN LINE, NOT A TIGHTER ONE (main 12-21, #398). Both numbers
#: used to be shorter than a healthy poller's worst case, so they failed it for
#: being slow:
#:   * one hung read costs 50s - the client caps a request at POLL_TOTAL_S (45s)
#:     and then sleeps min(5 * fails, 60) before retrying - so a 45s window
#:     could not see the round-trip that follows it (measured: 51s);
#:   * a turn runs inside the poll loop (`await self._route(item)`), so no
#:     stamp moves while it runs, and 45s of turn is an ordinary turn;
#:   * and 60s of age is below the same 50s-plus-a-turn.
#: health.POLL_DEAF_S is 150 for exactly this reason ("the long-poll window is
#: 50s and the stall watch fires at 150s") and agent.Stick.POLL_STALL_S is 150
#: too, "twice the worst case". A rehearsal that calls a poller wedged before
#: the app itself does is measuring its own patience. Pinned to both by
#: test_the_poll_limit_is_the_products_own_rule.
POLL_DEAF_LIMIT_S = 150.0
POLL_AGE_LIMIT_S = POLL_DEAF_LIMIT_S
POLL_STAMP_WAIT_S = POLL_DEAF_LIMIT_S

#: How long an open front turn excuses a quiet poller: the product's own rule
#: for "this turn is still work" - `front_timeout` (240 by default) plus
#: `agent.Stick.REAPER_GRACE_S` (45), the same comparison the reaper and the
#: compression hold use. Past that the turn is a corpse, and a quiet poller
#: beside a corpse is the wedge this check exists for. The number is pinned to
#: those two by test_the_turn_cap_is_the_products_own_rule, so it cannot drift
#: away from the rule it copies.
TURN_CAP_S = 285.0
#: How far a timestamp may be ahead of now and still count as a live turn. A
#: clock that steps back puts an open line in the future, and without this it
#: would read as live for the size of the step plus the cap (12-20, review).
TURN_SKEW_S = 5.0


def _turn_in_flight(log_path: str, now: float | None = None) -> bool:
    """Is a FRONT turn open right now, by the app's own log?

    THE POLLER AND THE TURN ARE ONE LOOP (12-20, #196): agent._poll_loop
    polls and handles in the same loop, so a quiet poller while a turn runs is
    the turn and not a wedge. The log says which - `turn_path` opens a
    message's turn and `turn_end` closes it.

    A TURN ENDS THE TURN IT OPENED (12-20, review). turn_end carried no
    identity, so any end closed whatever opening a reader was holding. A
    deferred end is written when a background task finishes, and workers
    finish while another message's turn is still running inline: A opens,
    delegates, B opens and is still running, A's deferred end arrives, and a
    single slot says "no turn" while B runs - a working poller then fails the
    quiet check. Both traces carry the origin key now (turn_path's mid,
    turn_end's mid, the same _origin_key), so the pairing is by id.

    ONLY THE FRONT LANE OPENS A TURN (12-20, review). delegate writes
    `turn_path` with lane "worker" and nothing closes it, so counting any
    turn_path would leave the poller reading as busy for the rest of the run
    after one delegated task.

    A TURN CANNOT EXCUSE A QUIET FOR EVER, OR FROM THE FUTURE (12-20, review).
    An open line is a live turn only inside TURN_CAP_S - past that it is a
    corpse, and a stuck turn is one of the shapes the soak is for - and only
    from a timestamp that is not ahead of now beyond a small skew, because a
    clock that steps back would otherwise make one line live for the skew plus
    the cap. A "stick up" line clears everything open before it: a boot means
    no turn from before it is running now.
    """
    now = time.time() if now is None else now
    opened: dict = {}
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if "turn_path" in line:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("event") == "turn_path" \
                            and ev.get("lane") == "front":
                        opened[str(ev.get("mid"))] = ev.get("ts")
                    continue
                if "turn_end" in line:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("event") != "turn_end":
                        continue
                    mid = ev.get("mid")
                    # an end with no id cannot be paired: it closes nothing,
                    # and the cap closes whatever it would have (a line like
                    # that only comes from a build older than this one)
                    if mid is not None:
                        opened.pop(str(mid), None)
                    continue
                if line.strip() == "stick up":
                    # THE BOOT LINE IS A PLAIN PRINT (12-20, review): it is
                    # `print("stick up")` in __main__, and matching it as a
                    # substring let any traced line that mentions it - an
                    # inbound message asking "is stick up?", a reply saying it
                    # - clear every open turn.
                    opened.clear()
    except OSError:
        return False
    for ts in opened.values():
        try:
            age = now - float(ts)
        except (TypeError, ValueError):
            continue          # an open line that cannot be dated is no evidence
        if -TURN_SKEW_S <= age <= TURN_CAP_S:
            return True
    return False


def _wait_stamp_or_turn(datadir: str, log_path: str, old,
                        seconds: float = POLL_STAMP_WAIT_S):
    """(the newest stamp, whether a live front turn was open when it ended).

    A WEDGED POLLER, NOT A SLOW TURN (12-20, review). This used to be a fixed
    wait for a new stamp with a window that had to stay above the slowest turn
    anyone had seen - 150s against a worst case of a 51s read timeout plus an
    87s turn, twelve seconds of margin, and the same false red the first time
    a turn ran a hundred seconds. A duration cannot test "the poller is
    wedged"; it can only test "this turn was shorter than the number I picked".
    So the wait is short and the log decides, inside the turn's own cap.
    """
    end = time.time() + seconds
    while time.time() < end:
        now = _poll_stamp(datadir)
        if now and old and now > old:
            return now, False
        time.sleep(1.0)
    return _poll_stamp(datadir), _turn_in_flight(log_path)


def _poll_round_trip(datadir: str, log_path: str, old,
                     seconds: float = POLL_STAMP_WAIT_S) -> tuple:
    """(did it round-trip, was a live turn open, what to say about it).

    THE VERDICT AS ITS OWN FUNCTION, SO IT CAN BE ASKED A SHORT QUESTION
    (main 12-21, #398). Written inline, the only thing that could exercise it
    was a four-minute deploy, and the window it used was never tried against a
    healthy poller that was merely slow - which is how 45s survived two
    reviews and then failed #398 twice. The tests drive this with a window of
    a second and get the same verdict the deploy gets, and the deploy's window
    is the app's own (see POLL_DEAF_LIMIT_S).
    """
    stamp2, busy = _wait_stamp_or_turn(datadir, log_path, old, seconds)
    fresh = bool(old and stamp2 and stamp2 > old)
    age = _poll_age(datadir)
    age_txt = "no stamp at all" if age is None else f"stamp {age:.0f}s old"
    if fresh:
        return True, busy, f"{old} -> {stamp2} inside {seconds:.0f}s"
    if busy:
        return True, True, (f"{old} -> {stamp2} inside {seconds:.0f}s (a turn "
                            "was in flight: a quiet poller here is the turn, "
                            "#196)")
    return False, False, (f"{old} -> {stamp2} inside {seconds:.0f}s with no "
                          f"turn in the log: the poller is wedged by the "
                          f"app's own rule (no round-trip in {seconds:.0f}s, "
                          f"{age_txt})")


def _survival(before: list, after: list) -> tuple:
    """(did the reboot keep what it knew, what to say about it).

    TWO QUESTIONS, TWO ANSWERS (main 12-21, #398). The old check ANDed "the
    reply text is in some row" with "the row count did not change", and its
    detail line read "9 rows, same as before" whatever had happened - so a red
    could not say whether rows were lost, the reply was missing, or a boot had
    added a line, and those are three different findings:
      * rows gone across the reboot is real data loss and outranks everything
        else in the queue;
      * every row kept and the reply in none of them means the answer is not
        where this check looks, which is the store path's question;
      * a row ADDED is not a loss at all - the app writes its own boot lines
        into `messages`, so the count was never the conversation.
    Rows are compared as (id, content): a row still there with the same text
    survived, and anything added since is named without failing.
    """
    have = {(int(r[0]), str(r[2])) for r in after}
    lost = [r for r in before if (int(r[0]), str(r[2])) not in have]
    carries = any(smoke.REPLY[:20] in str(r[2]) for r in after)
    added = len(after) - (len(before) - len(lost))
    if lost:
        ids = ", ".join(str(r[0]) for r in lost[:6])
        more = "" if len(lost) <= 6 else f" and {len(lost) - 6} more"
        detail = (f"{len(lost)} of {len(before)} rows are gone after the "
                  f"reboot (ids {ids}{more})")
        if not carries:
            detail += "; no surviving row carries the reply either"
        return False, detail
    if not carries:
        return False, (f"all {len(before)} rows survived, but none of them "
                       f"carries the reply ({smoke.REPLY[:20]!r}): the answer "
                       "is not in the column this check reads")
    detail = f"all {len(before)} rows kept, the reply among them"
    if added > 0:
        detail += (f"; {added} row(s) added since the reboot (a boot line is "
                   "not a loss)")
    return True, detail


def _pin_weekly_digest(datadir: str) -> bool:
    """Mark today's spend digest as already sent, before the app sends it.

    THE DAY IS NOT PART OF THIS REHEARSAL (12-20). `_weekly_digest` runs in
    the nightly job on Sundays, once a day per store, so on a Sunday it lands
    somewhere in the middle of the run: it was the first message after a push
    (the check that waits for an answer read it instead), and it can land
    between the row count taken before the reboot and the count after it,
    which then differs by the row it wrote. Either way the result depends on
    the weekday, and a test that depends on the day is not a flake to retry.
    Pinning the marker takes the digest out of this run; the digest has its
    own tests.
    """
    from . import usage as _usage
    path = os.path.join(datadir, "stick.db")
    if not os.path.exists(path):
        return False
    try:
        conn = sqlite3.connect(path, timeout=10)
        try:
            conn.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)",
                         ("weekly_digest", str(_usage.today())))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return True


def _poll_stamp_from_copy(datadir: str):
    """The poll stamp read from a COPY of the store, or None.

    The database, its -wal and its -shm are copied while the app is running:
    a copy takes no lock and changes nothing on the live side, which is the
    whole point (a read-write connection to a live store is what a diagnostic
    must never take). A copy taken mid-write can be unreadable; that is an
    unknown answer, and it is reported as one."""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="solus-pollcopy-")
    try:
        for suf in ("", "-wal", "-shm"):
            src = os.path.join(datadir, "stick.db" + suf)
            if os.path.exists(src):
                try:
                    shutil.copy2(src, os.path.join(tmp, "stick.db" + suf))
                except OSError:
                    return None
        copy = os.path.join(tmp, "stick.db")
        if not os.path.exists(copy):
            return None
        try:
            conn = sqlite3.connect("file:" + copy + "?mode=ro", uri=True,
                                   timeout=5)
        except sqlite3.Error:
            return None
        try:
            return conn.execute(
                "SELECT v FROM kv WHERE k='tg_last_poll'").fetchone()
        except sqlite3.Error:
            return None
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _poll_stamp(datadir: str) -> float | None:
    """The app's own record of its last completed Telegram poll.

    agent._note_poll writes tg_last_poll into the kv table (columns k and v).
    None means the key is absent, which is not the same as zero: a bot that
    has never completed a poll is exactly the case this is for.
    """
    path = os.path.join(datadir, "stick.db")
    if not os.path.exists(path):
        return None
    # NEVER A SECOND WRITER ON THE LIVE STORE (main 12-17): this used to fall
    # back to a plain read-write connection when the read-only URI could not
    # read a WAL the app holds open, and that fallback is a write handle on
    # his live database taken by a diagnostic. The harness runs in the same
    # minute as the orphans we are still trying to name, and this was the only
    # place in it that opened the store that way. A read-only connection is
    # tried first; when it cannot read the live WAL, the three files are
    # COPIED and the copy is read, which takes no lock and writes nothing;
    # when even that fails the answer is unknown, not a second writer.
    row = None
    try:
        conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True,
                               timeout=5)
    except sqlite3.Error:
        conn = None
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT v FROM kv WHERE k='tg_last_poll'").fetchone()
        except sqlite3.Error:
            row = None
        finally:
            conn.close()
    if row is None:
        row = _poll_stamp_from_copy(datadir)

    try:
        return float(row[0]) if row and row[0] else None
    except (TypeError, ValueError):
        return None


def _poll_age(datadir: str) -> float | None:
    """Seconds since the app last completed a poll round-trip."""
    stamp = _poll_stamp(datadir)
    return None if stamp is None else max(0.0, time.time() - stamp)


def _poll_age_ok(datadir: str, limit: float = POLL_AGE_LIMIT_S) -> bool:
    """Is the app's own poll age inside the limit?

    The message count alone cannot see a wedge: a stub can answer the push
    that arrived before the poll stopped and then never complete another
    round-trip. This reads what the app says about itself.
    """
    age = _poll_age(datadir)
    return age is not None and age <= limit


def _count(datadir: str, sql: str) -> int:
    path = _named(datadir, "stick", "db")
    if not os.path.exists(path):
        return 0
    conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    try:
        return int(conn.execute(sql).fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _schema(datadir: str) -> int:
    path = _named(datadir, "stick", "db")
    if not os.path.exists(path):
        return 0
    conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _layout(root: str, name: str) -> dict:
    """Where an install named `name` keeps its code, config and data."""
    prefix = os.path.join(root, f"opt/{name}")
    etc = os.path.join(root, f"etc/{name}")
    data = os.path.join(root, f"var/lib/{name}")
    return {"prefix": prefix, "etc": etc, "data": data,
            "datadir": os.path.join(data, "data"),
            "cfg": os.path.join(etc, "config.yaml"),
            "cfg_stub": os.path.join(etc, "config.rehearsal.yaml"),
            "py": os.path.join(prefix, "venv", "bin", "python")}


def predates_the_move(src: str, rev: str) -> bool:
    """Is `rev` from before the install moved to the Stick names (12-23)?

    The moved layout ships deploy/stick.service; a revision without it was
    installed under /opt/solus by its own installer, with SOLUS_* settings."""
    r = subprocess.run(["git", "-C", src, "cat-file", "-e",
                        f"{rev}:deploy/stick.service"],
                       capture_output=True, text=True)
    return r.returncode != 0


def _installer_for(src: str, rev: str, tmp: str) -> str:
    """The installer that puts `rev` on a box, as he would have run it.

    A revision from before the move is installed by the installer it shipped
    with, because that is what made the box he has: the current installer
    would put the old code under the new names, which no real box ever had.
    A clone sharing the source's objects holds that revision, so the old
    script finds its own deploy/ files beside it the way it expects."""
    if not predates_the_move(src, rev):
        return os.path.join(src, "deploy", "install.sh")
    out = os.path.join(tmp, "old-src")
    if not os.path.isdir(out):
        subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout",
                        src, out], check=True, capture_output=True)
        subprocess.run(["git", "-C", out, "checkout", "-q", "--detach", rev],
                       check=True, capture_output=True)
    return os.path.join(out, "deploy", "install.sh")


def _with_old_names(env: dict) -> dict:
    """The same settings under their SOLUS_* names too, for code that predates them."""
    out = dict(env)
    for k, v in env.items():
        if k.startswith("STICK_"):
            out["SOLUS_" + k[len("STICK_"):]] = v
    return out


def _as_moved(text: bytes) -> bytes:
    """What the move does to a config file: the names, and nothing else."""
    for a, b in ((b"SOLUS_", b"STICK_"), (b"/etc/solus", b"/etc/stick"),
                 (b"/opt/solus", b"/opt/stick"),
                 (b"/var/lib/solus", b"/var/lib/stick")):
        text = text.replace(a, b)
    return text


def _version_of(py: str, prefix: str, env: dict) -> str:
    rc, out = _run([py, "-m", "solus", "--version"], env,
                   cwd=os.path.join(prefix, "backend"), timeout=120)
    return (out.strip().splitlines() or ["?"])[0]


def run_upgrade_rehearsal(fast_venv: bool = False, keep: bool = False,
                          timeout: float = 600.0, soak: int = 5) -> dict:
    """Install the old revision, use it, upgrade to the new one, and check
    that his data, his config and his pairing are all still there."""
    rep = _Report()
    src, branch, head, dirty = _source()
    old = old_rev(src)
    # a box that cannot name the ref still gets a transcript that says so,
    # instead of a TypeError from slicing None (the needs check below is what
    # turns it into a named FAIL)
    old_s = old[:7] if old else "unresolved"
    tg = smoke.TelegramStub(initial=False)
    model = smoke.ModelStub()
    tmp = tempfile.mkdtemp(prefix="solus-upgrade-")
    root = os.path.join(tmp, "root")
    os.makedirs(root)
    prefix = os.path.join(root, "opt/stick")
    etc = os.path.join(root, "etc/stick")
    data = os.path.join(root, "var/lib/stick")
    datadir = os.path.join(data, "data")
    cfg = os.path.join(etc, "config.yaml")
    cfg_stub = os.path.join(etc, "config.rehearsal.yaml")
    py = os.path.join(prefix, "venv", "bin", "python")
    procs: list = []
    try:
        rep.say(f"source: {src}")
        rep.say(f"        upgrading from {OLD_REV_REF} {old_s} to {head[:7]} ({branch})"
                + (", working tree dirty" if dirty else ""))
        env = dict(os.environ)
        env.update({
            "STICK_ROOT": root, "STICK_NO_SYSTEMD": "1",
            "STICK_TG_TOKEN": FAKE_TOKEN,
            "STICK_TG_USER_ID": str(OWNER_ID), "STICK_TG_API": tg.url,
            "NVIDIA_API_KEY": REHEARSAL_KEY,
            "STICK_REHEARSAL_KEY": REHEARSAL_KEY, "PYTHONUNBUFFERED": "1",
            # THE SOAK IS THE COST, NOT THE VENV (main 12-17). install.sh waits
            # STICK_SOAK_SECONDS (120 by default) before its second read, and
            # a rehearsal pays that on every install step - five or six of
            # them - which is what made these unrunnable in a normal shell.
            # The rehearsal installs for real; it does not wait two minutes
            # six times to prove the process is still there. The line below
            # says the number, so nobody reads a short soak as a full deploy.
            "STICK_SOAK_SECONDS": str(soak),
        })
        if fast_venv:
            env["STICK_TEST_FAST"] = "1"
            rep.say(f"        venv: {_fast_python(tmp, env)} (fast run)")

        rep.step(1, 6, "an origin with the old revision and the new one")
        needs = old_rev_needs(src)
        if needs:
            rep.check(f"this box can install {OLD_REV_REF}", False,
                      "; ".join(needs))
            return {"ok": False, "checks": rep.checks, "lines": rep.lines}
        try:
            bare, old_b, new_b = _fixture_origin(tmp, src, old, head, env)
        except RuntimeError as exc:
            rep.check("two real revisions on one origin", False, str(exc))
            return {"ok": False, "checks": rep.checks, "lines": rep.lines}
        rep.check("two real revisions on one origin", True,
                  f"{old_b} {old_s} -> {new_b} {head[:7]} + a release commit")

        rep.say(f"        soak: {soak}s per install (a deploy waits "
                f"STICK_SOAK_SECONDS=120; the install itself is real)")
        rep.step(2, 6, "install the old revision and use it")
        # AN OLD REVISION IS INSTALLED THE WAY HIS BOX WAS (12-23): from before
        # the move to Stick, by its own installer, under /opt/solus with
        # SOLUS_* settings. The upgrade below is then the move itself.
        moved = predates_the_move(src, old)
        ol = _layout(root, "solus" if moved else "stick")
        prefix, etc, data, datadir = ol["prefix"], ol["etc"], ol["data"], ol["datadir"]
        cfg, cfg_stub, py = ol["cfg"], ol["cfg_stub"], ol["py"]
        up_line = "solus up" if moved else "stick up"
        old_names = _with_old_names if moved else dict
        env1 = old_names(dict(env, STICK_REPO=bare, STICK_BRANCH=old_b))
        rc, out = _run(["bash", _installer_for(src, old, tmp)],
                       env1, timeout=timeout)
        _soak_ok, _soak_line = _soak_verdict(out)
        if rc != 0:
            _install_tail(rep, out)
        rep.check("the old revision installed and came up", rc == 0
                  and up_line in out,
                  f"exit {rc}: {_soak_line}" if rc != 0 else f"exit {rc}")
        if _soak_ok is not None:
            # judged only when the install got as far as its own post-soak
            # check; before that there is nothing to say about liveness, and
            # saying it would read as a soak failure when the install stopped
            # earlier
            rep.check("the agent was still answering after the soak",
                      _soak_ok, _soak_line)
        h = _health(py, cfg, prefix, old_names(env))
        rep.check("health ok before the upgrade", h.get("ok") is True,
                  "; ".join(h.get("problems") or []) or "status ok")
        _stop_pid(datadir)
        try:
            ok = _stub_config(cfg, cfg_stub, model.url)
            _why = cfg_stub
        except _NoConfig as exc:
            ok, _why = False, f"no config to run against: {exc}"
        rep.check("the old revision answers a message", ok, _why)
        if not ok:
            # TERMINAL (main 12-17): with no config there is nothing to start,
            # and going on spent _wait_for's 90 seconds confirming it. A
            # missing config after a successful install and a missing config
            # after a failed install are different failures with the same
            # answer: stop here and say which.
            return {"ok": False, "checks": rep.checks, "lines": rep.lines}
        child = dict(env, STICK_TG_API=tg.url)
        log1 = os.path.join(tmp, "old.log")
        proc = _start(py, prefix, cfg_stub, old_names(child), log1)
        procs.append(proc)
        up = _wait_for(log1, up_line, proc, time.time() + 90)
        n_sent = len(tg.sent)
        tg.push(OWNER_ID, "remember this: the code word is otter")
        # a precondition, but its name still promises an answer: the model
        # stub answers every turn with smoke.REPLY, so a real turn matches and
        # only a non-answer (a boot line) fails (12-20, sweep)
        reply = _wait_reply(tg, proc, deadline=time.time() + 120, after=n_sent,
                            expect=smoke.REPLY)
        rep.check("the old revision answered, so there is data to lose",
                  up and reply is not None, (reply or "")[:80])
        # the pairing, made through the real code rather than written by hand
        from .pairing import Pairing
        pair_path = os.path.join(datadir, "telegram_pairing.json")
        pairing = Pairing(pair_path)
        code = pairing.request(OWNER_ID, "the owner")
        approved = pairing.approve(code) if code else False
        pairing = Pairing(pair_path)
        rep.check("a pairing exists before the upgrade",
                  bool(approved) and OWNER_ID in pairing.approved(),
                  f"approved {sorted(pairing.approved())}")
        _stop(proc)
        procs.clear()

        rep.step(3, 6, "what he has before the upgrade")
        before = {
            "config": open(cfg, "rb").read(),
            "pairing": open(pair_path, "rb").read(),
            "approved": sorted(pairing.approved()),
            "messages": _count(datadir, "SELECT count(*) FROM messages"),
            "memory": _count(datadir, "SELECT count(*) FROM memory"),
            "kv": _count(datadir, "SELECT count(*) FROM kv"),
            "schema": _schema(datadir),
            "version": _version_of(py, prefix, old_names(env)),
        }
        rep.say(f"        {before['messages']} messages, {before['memory']} "
                f"memory rows, {before['kv']} kv rows, schema "
                f"{before['schema']}, {before['version']}")

        rep.step(4, 6, "the upgrade: the same command, the new revision")
        env2 = dict(env, STICK_REPO=bare, STICK_BRANCH=new_b)
        rc, out = _run(["bash", os.path.join(src, "deploy", "install.sh")],
                       env2, timeout=timeout)
        nl = _layout(root, "stick")
        prefix, etc, data, datadir = nl["prefix"], nl["etc"], nl["data"], nl["datadir"]
        cfg, cfg_stub, py = nl["cfg"], nl["cfg_stub"], nl["py"]
        pair_path = os.path.join(datadir, "telegram_pairing.json")
        if moved:
            rep.check("it moved the old install to the Stick names",
                      "moving the solus install" in out
                      and not os.path.exists(ol["prefix"])
                      and os.path.exists(os.path.join(datadir, "stick.db")),
                      f"{ol['prefix']} -> {prefix}")
        _soak_ok, _soak_line = _soak_verdict(out)
        if rc != 0:
            _install_tail(rep, out)
        rep.check("the upgrade finished", rc == 0,
                  f"exit {rc}: {_soak_line}" if rc != 0 else f"exit {rc}")
        if _soak_ok is not None:
            rep.check("the agent was still answering after the soak",
                      _soak_ok, _soak_line)
        rep.check("it fetched the new revision rather than recloning",
                  "updating the existing checkout" in out)
        rep.check("it ran the migration preflight on a copy",
                  "upgrade preflight" in out)
        rep.check("it recorded what it replaced",
                  os.path.exists(os.path.join(datadir, ".previous-version")))
        ver = _version_of(py, prefix, env)
        rep.check("the new revision is what is installed", "1.1.0" in ver,
                  ver)

        rep.step(5, 6, "his data, his config and his pairing are still there")
        after = {
            "config": open(cfg, "rb").read(),
            "pairing": open(pair_path, "rb").read(),
            "approved": sorted(Pairing(pair_path).approved()),
            "messages": _count(datadir, "SELECT count(*) FROM messages"),
            "memory": _count(datadir, "SELECT count(*) FROM memory"),
            "kv": _count(datadir, "SELECT count(*) FROM kv"),
            "schema": _schema(datadir),
        }
        rep.check("the config was not touched" if not moved else
                  "the config was not touched beyond the names",
                  after["config"] == (_as_moved(before["config"]) if moved
                                      else before["config"]))
        rep.check("the pairing file was not touched",
                  after["pairing"] == before["pairing"])
        rep.check("he is still paired", after["approved"] == before["approved"],
                  str(after["approved"]))
        rep.check("every message is still there",
                  after["messages"] >= before["messages"],
                  f"{before['messages']} -> {after['messages']}")
        rep.check("his memory is still there",
                  after["memory"] >= before["memory"],
                  f"{before['memory']} -> {after['memory']}")
        rep.check("the store still opens and the schema did not go backwards",
                  after["schema"] >= before["schema"],
                  f"{before['schema']} -> {after['schema']}")

        rep.step(6, 6, "it says what changed, and it still answers")
        rc, out = _run([py, "-m", "solus", "--whats-new", cfg_stub], child,
                       cwd=os.path.join(prefix, "backend"), timeout=120)
        rep.check("whats-new names the new version", "1.1.0" in out,
                  out.strip().splitlines()[0][:120] if out.strip() else "")
        rep.check("whats-new says what changed",
                  "rehearses itself" in out or "What changed" in out,
                  "the 1.1.0 entry" if "rehearses itself" in out else out[-160:])
        _stop_pid(datadir)
        log2 = os.path.join(tmp, "new.log")
        proc = _start(py, prefix, cfg_stub, child, log2)
        procs.append(proc)
        up = _wait_for(log2, "stick up", proc, time.time() + 90)
        n_sent = len(tg.sent)
        tg.push(OWNER_ID, "what was the code word?")
        # THE UPGRADED APP HAS TO ANSWER, NOT SAY SOMETHING (12-20, review).
        # This check is named "it answers after the upgrade" and it took any
        # message after the mark, so a boot line satisfied a check named "it
        # answers" and an upgrade that came up mute would pass.
        #
        # IT STANDS ON THE CHECK'S SHAPE, NOT ON A NAMED LINE (12-20). The
        # backup line cannot be the one here: backupcheck.boot_line says it
        # once a day per store and the old revision (OLD_REV_REF) already carries
        # it and calls it at boot, so the earlier boot in the same data dir
        # consumes it and the boot being timed says nothing. What could arrive
        # there is any other boot line - disk_boot, a crash note, a recovery
        # note - or the weekly digest on a Sunday where the earlier boot did
        # not already send it. Nobody has to name which one to see the defect:
        # the wait is asked "did it answer" and takes "did it say anything".
        reply = _wait_reply(tg, proc, deadline=time.time() + 120, after=n_sent,
                            expect=smoke.REPLY)
        rep.check("it answers after the upgrade", up and reply is not None,
                  (reply or "")[:80])
        rep.check("health ok after the upgrade",
                  _health(py, cfg_stub, prefix, child).get("ok") is True)
    finally:
        for proc in procs:
            _stop(proc)
        tg.stop()
        model.stop()
        survivors = _stop_datadirs((datadir,))
        if keep or survivors:
            rep.say(f"kept: {tmp}"
                    + (" - a process was still running in it" if survivors
                       else ""))
        elif not _remove_root(tmp, ()):
            rep.say(f"kept: {tmp} - its files could not be removed")
    ok = all(rep.checks.values())
    return {"ok": ok, "checks": rep.checks, "lines": rep.lines}


def run_rollback_rehearsal(fast_venv: bool = False, keep: bool = False,
                           timeout: float = 600.0, soak: int = 5) -> dict:
    """Upgrade a real install, then roll it back, and check the data survives.

    The upgrade rehearsal proved .previous-version is written; nothing ran the
    rollback itself. It is the one command that runs an OLDER build against
    data a NEWER one has already migrated, which is exactly the case that
    mangles a store when it is wrong.
    """
    rep = _Report()
    src, branch, head, dirty = _source()
    old = old_rev(src)
    # a box that cannot name the ref still gets a transcript that says so,
    # instead of a TypeError from slicing None (the needs check below is what
    # turns it into a named FAIL)
    old_s = old[:7] if old else "unresolved"
    tg = smoke.TelegramStub(initial=False)
    model = smoke.ModelStub()
    tmp = tempfile.mkdtemp(prefix="solus-rollback-")
    root = os.path.join(tmp, "root")
    os.makedirs(root)
    prefix = os.path.join(root, "opt/stick")
    etc = os.path.join(root, "etc/stick")
    data = os.path.join(root, "var/lib/stick")
    datadir = os.path.join(data, "data")
    cfg = os.path.join(etc, "config.yaml")
    cfg_stub = os.path.join(etc, "config.rehearsal.yaml")
    py = os.path.join(prefix, "venv", "bin", "python")
    procs: list = []
    try:
        rep.say(f"source: {src}")
        rep.say(f"        {OLD_REV_REF} {old_s} -> {head[:7]} -> back to {old_s}")
        env = dict(os.environ)
        env.update({
            "STICK_ROOT": root, "STICK_NO_SYSTEMD": "1",
            "STICK_TG_TOKEN": FAKE_TOKEN,
            "STICK_TG_USER_ID": str(OWNER_ID), "STICK_TG_API": tg.url,
            "NVIDIA_API_KEY": REHEARSAL_KEY,
            "STICK_REHEARSAL_KEY": REHEARSAL_KEY, "PYTHONUNBUFFERED": "1",
            # THE SOAK IS THE COST, NOT THE VENV (main 12-17). install.sh waits
            # STICK_SOAK_SECONDS (120 by default) before its second read, and
            # a rehearsal pays that on every install step - five or six of
            # them - which is what made these unrunnable in a normal shell.
            # The rehearsal installs for real; it does not wait two minutes
            # six times to prove the process is still there. The line below
            # says the number, so nobody reads a short soak as a full deploy.
            "STICK_SOAK_SECONDS": str(soak),
        })
        if fast_venv:
            env["STICK_TEST_FAST"] = "1"
            rep.say(f"        venv: {_fast_python(tmp, env)} (fast run)")

        rep.say(f"        soak: {soak}s per install (a deploy waits "
                f"STICK_SOAK_SECONDS=120; the install itself is real)")
        rep.step(1, 5, "an install with data, upgraded once")
        needs = old_rev_needs(src)
        if needs:
            rep.check(f"this box can install {OLD_REV_REF}", False,
                      "; ".join(needs))
            return {"ok": False, "checks": rep.checks, "lines": rep.lines}
        try:
            bare, old_b, new_b = _fixture_origin(tmp, src, old, head, env)
        except RuntimeError as exc:
            rep.check("two real revisions on one origin", False, str(exc))
            return {"ok": False, "checks": rep.checks, "lines": rep.lines}
        # installed the way his box was: see run_upgrade_rehearsal
        moved = predates_the_move(src, old)
        ol = _layout(root, "solus" if moved else "stick")
        prefix, etc, data, datadir = ol["prefix"], ol["etc"], ol["data"], ol["datadir"]
        cfg, cfg_stub, py = ol["cfg"], ol["cfg_stub"], ol["py"]
        up_line = "solus up" if moved else "stick up"
        old_names = _with_old_names if moved else dict
        rc, out = _run(["bash", _installer_for(src, old, tmp)],
                       old_names(dict(env, STICK_REPO=bare, STICK_BRANCH=old_b)),
                       timeout=timeout)
        _soak_ok, _soak_line = _soak_verdict(out)
        if rc != 0:
            _install_tail(rep, out)
        rep.check("the old revision installed", rc == 0,
                  f"exit {rc}: {_soak_line}" if rc != 0 else f"exit {rc}")
        if _soak_ok is not None:
            rep.check("the agent was still answering after the soak",
                      _soak_ok, _soak_line)
        _stop_pid(datadir)
        try:
            ok = _stub_config(cfg, cfg_stub, model.url)
            _why = cfg_stub
        except _NoConfig as exc:
            ok, _why = False, f"no config to run against: {exc}"
        rep.check("the old revision answers a message", ok, _why)
        if not ok:
            # TERMINAL (main 12-17): with no config there is nothing to start,
            # and going on spent _wait_for's 90 seconds confirming it. A
            # missing config after a successful install and a missing config
            # after a failed install are different failures with the same
            # answer: stop here and say which.
            return {"ok": False, "checks": rep.checks, "lines": rep.lines}
        child = dict(env, STICK_TG_API=tg.url)
        log1 = os.path.join(tmp, "old.log")
        proc = _start(py, prefix, cfg_stub, old_names(child), log1)
        procs.append(proc)
        up = _wait_for(log1, up_line, proc, time.time() + 90)
        n = len(tg.sent)
        tg.push(OWNER_ID, "remember this: the code word is heron")
        reply = _wait_reply(tg, proc, deadline=time.time() + 120, after=n,
                            expect=smoke.REPLY)
        rep.check("it answered, so there is data to lose",
                  up and ok and reply is not None, (reply or "")[:60])
        _stop(proc)
        procs.clear()
        before = {"messages": _count(datadir, "SELECT count(*) FROM messages"),
                  "kv": _count(datadir, "SELECT count(*) FROM kv")}
        rc, out = _run(["bash", os.path.join(src, "deploy", "install.sh")],
                       dict(env, STICK_REPO=bare, STICK_BRANCH=new_b),
                       timeout=timeout)
        nl = _layout(root, "stick")
        prefix, etc, data, datadir = nl["prefix"], nl["etc"], nl["data"], nl["datadir"]
        cfg, cfg_stub, py = nl["cfg"], nl["cfg_stub"], nl["py"]
        _soak_ok, _soak_line = _soak_verdict(out)
        if rc != 0:
            _install_tail(rep, out)
        rep.check("the upgrade went through", rc == 0,
                  f"exit {rc}: {_soak_line}" if rc != 0 else f"exit {rc}")
        if _soak_ok is not None:
            rep.check("the agent was still answering after the soak",
                      _soak_ok, _soak_line)
        rep.check("the newer build is what is installed now",
                  "1.1.0" in _version_of(py, prefix, env),
                  _version_of(py, prefix, env))
        schema_new = _schema(datadir)
        _stop_pid(datadir)

        rep.step(2, 5, "the rollback")
        rc, out = _run(["bash", os.path.join(src, "deploy", "install.sh"),
                        "--rollback"],
                       dict(env, STICK_REPO=bare, STICK_BRANCH=new_b),
                       timeout=timeout)
        _soak_ok, _soak_line = _soak_verdict(out)
        if rc != 0:
            _install_tail(rep, out)
        if _soak_ok is not None:
            rep.check("the agent was still answering after the soak",
                      _soak_ok, _soak_line)
        if moved:
            # A VERSION FROM BEFORE THE MOVE CANNOT COME BACK (12-23): its code
            # expects /opt/solus and the solus user, which the move renamed.
            # The rollback has to refuse in words and leave the box as it was.
            rep.check("the rollback refused, since the old build is from before the move",
                      rc != 0 and "cannot be rolled back to" in out,
                      (out.strip().splitlines() or [""])[-1][:160])
            ver = _version_of(py, prefix, env)
            rep.check("the newer build is still installed", "1.1.0" in ver, ver)
        else:
            rep.check("the rollback finished", rc == 0,
                      (out.strip().splitlines() or [""])[-1][:120])
            rep.check("it said what it went back to",
                      "rolled back to" in out and "1.0.0" in out)
            ver = _version_of(py, prefix, env)
            rep.check("the old build is installed again", "1.0.0" in ver, ver)
            rep.check("the record of the previous version is gone",
                      not os.path.exists(os.path.join(datadir,
                                                      ".previous-version")))

        rep.step(3, 5, "his data is still there and still readable")
        after = {"messages": _count(datadir, "SELECT count(*) FROM messages"),
                 "kv": _count(datadir, "SELECT count(*) FROM kv")}
        rep.check("every message is still there",
                  after["messages"] >= before["messages"],
                  f"{before['messages']} -> {after['messages']}")
        rep.check("the store still opens" + ("" if moved else " on the older build"),
                  _schema(datadir) >= 0 and after["messages"] > 0,
                  f"schema {schema_new} -> {_schema(datadir)}")

        rep.step(4, 5, "it still runs and answers" if moved else
                 "the older build runs and answers again")
        # the installer started the old code itself; the rehearsal wants its
        # own process on the stub config, and a second one cannot take the lock
        _stop_pid(datadir)
        log2 = os.path.join(tmp, "rolled-back.log")
        proc = _start(py, prefix, cfg_stub, child, log2)
        procs.append(proc)
        up = _wait_for(log2, "stick up", proc, time.time() + 90)
        rep.check("it came up on the " + ("same build" if moved else "older build"),
                  up, log2)
        n = len(tg.sent)
        tg.push(OWNER_ID, "what was the code word?")
        # same shape as the upgrade check: the name promises an answer, so a
        # boot line is not one (12-20, review)
        reply = _wait_reply(tg, proc, deadline=time.time() + 120, after=n,
                            expect=smoke.REPLY)
        rep.check("it answers after the rollback", reply is not None,
                  (reply or "")[:60])

        rep.step(5, 5, "what is left to look at")
        rep.say("        (kept: " + ("yes" if keep else "no") + ")")
    finally:
        for proc in procs:
            _stop(proc)
        tg.stop()
        model.stop()
        survivors = _stop_datadirs((datadir,))
        if keep or survivors:
            rep.say(f"kept: {tmp}"
                    + (" - a process was still running in it" if survivors
                       else ""))
        elif not _remove_root(tmp, ()):
            rep.say(f"kept: {tmp} - its files could not be removed")
    ok = all(rep.checks.values())
    return {"ok": ok, "checks": rep.checks, "lines": rep.lines}


def main_rollback(fast_venv: bool = False, keep: bool = False) -> int:
    result = run_rollback_rehearsal(fast_venv=fast_venv, keep=keep)
    passed = sum(1 for v in result["checks"].values() if v)
    total = len(result["checks"])
    if result["ok"]:
        print(f"\nrollback rehearsal passed: {passed}/{total} checks, install "
              "-> upgrade -> roll back -> data kept and answering")
        return 0
    print(f"\nrollback rehearsal FAILED: {passed}/{total} checks passed")
    return 1


def main_upgrade(fast_venv: bool = False, keep: bool = False) -> int:
    result = run_upgrade_rehearsal(fast_venv=fast_venv, keep=keep)
    passed = sum(1 for v in result["checks"].values() if v)
    total = len(result["checks"])
    if result["ok"]:
        print(f"\nupgrade rehearsal passed: {passed}/{total} checks, install "
              "-> use it -> upgrade -> data, config, pairing, answers")
        return 0
    print(f"\nupgrade rehearsal FAILED: {passed}/{total} checks passed")
    return 1
