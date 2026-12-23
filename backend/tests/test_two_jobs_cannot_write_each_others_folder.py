"""Issue #48, the isolation half: two jobs, one folder each, and neither can
write into the other's.

The lane that built the per-job folders and the cleanup proved the folders are
different and that every end of a job removes its own (PR #153). What it could
not prove is the isolation itself: that needs a real confined shell, and its
box could not run one. These tests drive two real background jobs with real
commands, and each one STATES which situation it ran in:

  - bubblewrap: the command runs in a namespace where the scratch root is
    read-only and only its own folder is writable again;
  - landlock, when bubblewrap is out: the wall is built from the command's own
    folder, so a sibling folder is outside it.

A third situation exists and is not a pass: on a box where nothing confines a
command (the honest last rung) the folders are separated by nothing, and the
test says so and skips instead of reporting a property that was not measured.

The measurement that made the bubblewrap half necessary, before the read-only
bind existed: two jobs each wrote a file into the other's folder and both
succeeded, because the workspace is bound read-write and a job's folder lives
inside it.
"""
import os
import time

import pytest

from stick import bgjob, confinement, shellrun


def _scratch(ws, task):
    path = os.path.join(str(ws), ".stick-out", f"w{task}")
    shellrun.make_scratch(path)
    return path


def _job(data, cwd, cmd, task):
    """Start one real background job and wait for the last line of its log."""
    rec = bgjob.start(cmd, data_dir=str(data), cwd=str(cwd), sandbox=True,
                      task=task)
    assert rec.get("id"), rec
    log = rec["log"]
    for _ in range(200):
        try:
            text = open(log, encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        if "SOLUS-EXIT" in text:
            return rec, text
        time.sleep(0.05)
    raise AssertionError("the job never reached its last line: "
                         + open(log, encoding="utf-8",
                                errors="replace").read()[-400:])


def _drive(tmp_path, monkeypatch):
    """Two real jobs, the same relative path in each, and a cross write."""
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    confinement.reset()
    one = _scratch(ws, 4801)
    two = _scratch(ws, 4802)
    pick = confinement.choose(str(ws), str(data))
    # TWO REAL COMMANDS, one in each job: each writes the SAME relative path
    # in its own folder, reads it back, and then tries to write into the
    # other job's folder.
    cmd_one = (f"printf 'one\\n' > shared.txt; cat shared.txt; "
               f"printf pwn > {two}/from-one.txt 2>&1; printf 'END\\n'")
    cmd_two = (f"printf 'two\\n' > shared.txt; cat shared.txt; "
               f"printf pwn > {one}/from-two.txt 2>&1; printf 'END\\n'")
    _rec1, log1 = _job(data, one, cmd_one, 4801)
    _rec2, log2 = _job(data, two, cmd_two, 4802)
    return pick, one, two, log1, log2


def _assert_isolated(pick, one, two, log1, log2):
    """The property, asserted for whichever rung the box actually used."""
    # the same relative path in two jobs is two files, not one
    assert open(os.path.join(one, "shared.txt")).read().strip() == "one"
    assert open(os.path.join(two, "shared.txt")).read().strip() == "two"
    crossed = (os.path.exists(os.path.join(two, "from-one.txt"))
               or os.path.exists(os.path.join(one, "from-two.txt")))
    assert not crossed, (
        f"one job wrote into the other's folder under {pick['rung']}: "
        f"{sorted(os.listdir(one))} / {sorted(os.listdir(two))}")
    # and the refusal is in the job's own words, not just an absent file
    assert ("Permission denied" in log1 or "No such file" in log1
            or "Read-only file system" in log1), log1[-400:]
    assert ("Permission denied" in log2 or "No such file" in log2
            or "Read-only file system" in log2), log2[-400:]


def test_under_bubblewrap_two_jobs_share_no_writable_folder(tmp_path,
                                                            monkeypatch):
    """SITUATION ONE: bubblewrap proves itself here, so the jobs run in
    namespaces where the scratch root is read-only and only the job's own
    folder is writable."""
    if shellrun.sandbox_state().get("state") != "passed":
        pytest.skip("no provable bubblewrap on this box: the landlock "
                    "situation is the test below")
    pick, one, two, log1, log2 = _drive(tmp_path, monkeypatch)
    assert pick["rung"] == "bwrap", pick
    _assert_isolated(pick, one, two, log1, log2)


def test_under_the_landlock_wall_two_jobs_share_no_writable_folder(
        tmp_path, monkeypatch):
    """SITUATION TWO: bubblewrap is out, the landlock wall is what confines,
    and the wall is built from the job's own folder, so a sibling is outside
    it."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.setattr(shellrun, "_STATE", {}, raising=False)
    if not __import__("stick.landlock", fromlist=["probe"]).probe()["available"]:
        pytest.skip("no landlock on this box: neither situation can be "
                    "measured here")
    pick, one, two, log1, log2 = _drive(tmp_path, monkeypatch)
    assert pick["rung"] == "landlock", pick
    _assert_isolated(pick, one, two, log1, log2)


def test_with_nothing_confining_the_test_says_so_instead_of_passing(
        tmp_path, monkeypatch):
    """THE THIRD SITUATION, which is not a pass: on a box with no confinement
    the two folders are separated by nothing, so this says which rung it was
    and skips rather than reporting isolation that was never measured."""
    from stick import landlock, sandbox
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.setattr(shellrun, "_STATE", {}, raising=False)
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0, "why": ""})
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "not attempted"})

    def _gone(*a, **k):
        raise sandbox.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(sandbox, "resolve_launcher", _gone)
    pick, one, two, _l1, _l2 = _drive(tmp_path, monkeypatch)
    assert pick["rung"] == "unconfined", pick
    crossed = (os.path.exists(os.path.join(two, "from-one.txt"))
               or os.path.exists(os.path.join(one, "from-two.txt")))
    pytest.skip("nothing confines a command on this box (rung "
                + str(pick["rung"]) + "), so the folders are separated by "
                "nothing and the cross write "
                + ("landed" if crossed else "did not land") +
                ". The isolation claim cannot be measured here.")
