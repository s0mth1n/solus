"""An upgrade on a running install, and going back if it goes wrong.

The origin here is a real git repository cloned from this tree, with real
commits on top: a version bump, a new migration, and (for the failure case) a
migration that cannot run. The install script runs for real into a temp root,
so the whole path is the one a box takes.
"""
import json
import os
import shutil
import subprocess
import sys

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
    mig = src / "backend" / "solus" / "migrations.py"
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


def _fakebin(tmp_path):
    b = tmp_path / "fakebin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "systemctl.log"
    (b / "systemctl").write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nexit 0\n")
    (b / "runuser").write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
    for f in ("systemctl", "runuser"):
        os.chmod(b / f, 0o755)
    return b, log


def _env(tmp_path, repo, fakebin):
    e = dict(os.environ)
    e.update({"PATH": f"{fakebin}:{e['PATH']}",
              "SOLUS_ROOT": str(tmp_path / "root"),
              "SOLUS_REPO": str(repo), "SOLUS_BRANCH": "main",
              "SOLUS_TEST_FAST": "1",
              "SOLUS_TG_TOKEN": "123:fake", "SOLUS_TG_USER_ID": "424242",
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
    data = root / "var/lib/solus"
    # his data, written by the running version: the db lives in the dir the
    # config's paths.data points at, and the upgrade record sits beside it
    import sqlite3
    datadir = data / "data"
    os.makedirs(datadir / "backups", exist_ok=True)
    db = datadir / "solus.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, "
                "v TEXT NOT NULL)")
    con.execute("INSERT INTO kv(k, v) VALUES ('his_memory', 'he likes tea')")
    con.commit()
    con.execute("PRAGMA user_version=3")
    con.commit()
    con.close()
    cfg = (root / "etc/solus/config.yaml").read_text()
    keys = (root / "etc/solus/solus.env").read_text()
    return {"tmp": tmp_path, "src": src, "bare": bare, "fakebin": fakebin,
            "log": log, "root": root, "data": data, "datadir": datadir,
            "db": db, "cfg": cfg, "keys": keys}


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
    assert (box["root"] / "opt/solus/VERSION").read_text().strip() == "1.0.1"
    # his data is there, and the migration really ran on it
    kv = _read_kv(box["db"])
    assert kv["his_memory"] == "he likes tea"
    assert kv["upgraded_to"] == "1.0.1"
    # config and keys are untouched
    assert (box["root"] / "etc/solus/config.yaml").read_text() == box["cfg"]
    assert (box["root"] / "etc/solus/solus.env").read_text() == box["keys"]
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
    assert (box["root"] / "opt/solus/VERSION").read_text().strip() == "1.0.0"
    # the data went back with it, because the old build reads schema 3
    assert "restored" in r.stdout
    kv = _read_kv(box["db"])
    assert kv["his_memory"] == "he likes tea"
    assert "upgraded_to" not in kv
    # config and keys were never touched
    assert (box["root"] / "etc/solus/config.yaml").read_text() == box["cfg"]
    assert (box["root"] / "etc/solus/solus.env").read_text() == box["keys"]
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
    assert (box["root"] / "opt/solus/VERSION").read_text().strip() == "1.0.0"
    assert _read_kv(box["db"]) == before
    assert not (box["datadir"] / ".previous-version").exists()


def test_a_second_upgrade_is_a_no_op(box):
    _commit_version(box["src"], box["bare"], "1.0.1")
    assert _install(box["tmp"], box["bare"], box["fakebin"]).returncode == 0
    restarts = box["log"].read_text().count("restart solus")
    r = _install(box["tmp"], box["bare"], box["fakebin"])
    assert r.returncode == 0
    assert "already current" in r.stdout
    assert box["log"].read_text().count("restart solus") == restarts
    assert (box["root"] / "opt/solus/VERSION").read_text().strip() == "1.0.1"
