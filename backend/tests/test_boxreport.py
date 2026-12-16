"""One screen: every section answers, one bad section does not take the
others down, and the exit code tells the truth.
"""
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import boxreport
from solus.store import Store


def _box(tmp_path, *, backup=True, bad_backup=False):
    data = tmp_path / "data"
    os.makedirs(data / "backups")
    s = Store(str(data))
    try:
        for i in range(3):
            s.add_message("main", "user", f"m{i}")
    finally:
        s.close()
    if backup:
        snap = data / "backups" / f"solus-{time.strftime('%Y%m%d-%H%M%S')}.db"
        src = sqlite3.connect(str(data / "solus.db"))
        out = sqlite3.connect(str(snap))
        src.backup(out)
        out.close()
        src.close()
        if bad_backup:
            with open(snap, "r+b") as f:
                f.truncate(os.path.getsize(snap) // 2)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""deployment: "a box"
services:
  app_api: true
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: NOPE_KEY
    model: m1
    keyless: true
paths:
  data: {data}
""")
    return str(cfg)


def test_every_section_answers(tmp_path):
    r = boxreport.collect(_box(tmp_path))
    names = [s["name"] for s in r["sections"]]
    assert names == ["health", "sandbox", "shell", "update", "disk",
                     "memory", "backup", "budget"]
    for s in r["sections"]:
        assert s["line"]
        assert "\n" not in s["line"]


def test_a_bad_section_does_not_take_the_others_down(tmp_path):
    r = boxreport.collect(_box(tmp_path, bad_backup=True))
    assert r["ok"] is False
    bad = [s for s in r["sections"] if not s["ok"]]
    # health is bad here because no agent is running in this test; the point
    # is that the broken backup is named and the rest still answer
    assert "backup" in [s["name"] for s in bad]
    assert [s for s in r["sections"] if s["name"] == "backup"][0]["ok"] is False
    b = [s for s in r["sections"] if s["name"] == "backup"][0]
    assert "does not restore" in b["line"]
    # the disk and memory lines are still there
    ok_names = [s["name"] for s in r["sections"] if s["ok"]]
    assert "disk" in ok_names and "memory" in ok_names


def test_the_screen_names_what_it_checked_not_the_whole_box(tmp_path):
    # THE HEADER USED TO SAY "all fine", WHICH IS A VERDICT ON THE BOX
    # (main 12-16). What the code knows is whether the checks below it are
    # ok; a check it never runs cannot make the box fine, and a reader
    # cannot tell the difference from the sentence alone.
    r = boxreport.collect(_box(tmp_path))
    text = boxreport.render(r)
    assert text.startswith("solus ")
    assert "all fine" not in text, text
    assert "something is wrong" in text or "every check below is ok" in text
    assert text.count("\n") >= 5
    assert "[ok  ]" in text or "[BAD ]" in text


def test_the_exit_code_follows_the_worst_section(tmp_path):
    good = boxreport.main(_box(tmp_path))
    assert good == 1              # health is bad: nothing is running here
    assert boxreport.main(str(tmp_path / "nope.yaml")) == 2


def test_the_sandbox_state_is_on_the_screen(tmp_path, monkeypatch):
    """A box running shell commands unconfined must say so here, in the one
    place the operator looks, not leave him to find out."""
    from solus import shellrun
    cfg = _box(tmp_path)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed", "reason":
                                 "launcher_missing"})
    monkeypatch.setattr(shellrun, "require_sandbox_state",
                        lambda: {"state": "not_required", "reason": ""})
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "sandbox"][0]
    assert sec["ok"] is False
    assert "NOT in force" in sec["line"]
    assert "bubblewrap is not installed" in sec["line"]
    assert "not confined" in sec["line"]
    assert r["ok"] is False

    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "passed", "launcher": "bwrap"})
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "sandbox"][0]
    assert sec["ok"] is True
    assert "confined" in sec["line"]


def test_the_screen_says_which_file_it_could_not_read(tmp_path, monkeypatch):
    """A config that exists and cannot be read is not a config that says no,
    and the one line the operator reads must name it instead of naming a
    variable that was never set (main 12-16)."""
    from solus import shellrun
    cfg = _box(tmp_path)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed", "reason":
                                 "launcher_missing"})
    monkeypatch.setattr(shellrun, "require_sandbox_state", lambda: {
        "state": "cannot_tell",
        "reason": "the config at /etc/solus/config.yaml could not be read "
                  "(PermissionError), so this box cannot tell whether shell "
                  "commands must be confined"})
    r = boxreport.collect(cfg)
    sec = [s for s in r["sections"] if s["name"] == "sandbox"][0]
    assert "could not be read" in sec["line"]
    assert "refused rather than run unconfined" in sec["line"]
    assert "SOLUS_REQUIRE_SANDBOX is set" not in sec["line"]
