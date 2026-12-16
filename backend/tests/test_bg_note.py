"""A background job says whether it ran confined, and why not.

The row (12-16): on a box where /bin/bwrap exists but cannot be executed, a
background command ran unconfined and the note said nothing about it at all -
"Finished. Exit 0. Last lines: ..." - so he could not tell a sandboxed job
from an unconfined one. bgjob.render appended "Ran inside the sandbox." only
when the flag was true, and there was no false branch.

The three reasons sandbox_kind() already distinguishes are kept apart, because
"it did not run in a sandbox" sends someone hunting for a package that is
installed, and "the sandbox could not start" sends them somewhere else again.
"""
from solus import bgjob, shellrun

FINISHED = {"found": True, "status": "finished", "exit_code": 0,
            "tail": ["inside", "ok"]}


def _note(**kw):
    return bgjob.render(dict(FINISHED, **kw))


def test_an_unconfined_job_says_so_plainly():
    note = _note(sandboxed=False, sandbox_reason="missing")
    assert "without the sandbox" in note
    assert "Ran inside the sandbox" not in note
    assert "Exit 0." in note and "ok" in note


def test_each_reason_gets_its_own_sentence():
    notes = {kind: _note(sandboxed=False, sandbox_reason=kind)
             for kind in ("missing", "could_not_run", "ran", "off")}
    sentences = {kind: [l for l in n.splitlines() if "sandbox" in l][0]
                 for kind, n in notes.items()}
    assert len(set(sentences.values())) == 4, sentences
    assert "no sandbox" in sentences["missing"]
    assert "could not start" in sentences["could_not_run"]
    assert "did not hold" in sentences["ran"]
    assert "off" in sentences["off"]


def test_a_confined_job_still_says_inside_and_never_the_other():
    note = _note(sandboxed=True, sandbox_reason="")
    assert "Ran inside the sandbox" in note
    assert "without the sandbox" not in note


def test_start_records_why_it_could_not_confine(tmp_path, monkeypatch):
    """The reason is recorded when the job starts, not read back later: the
    box's state can change between the job and the question about it."""
    monkeypatch.setattr(shellrun, "bwrap_available", lambda: False)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "not_executable",
                                 "launcher": "/bin/bwrap"})
    row = bgjob.start("echo hi", data_dir=str(tmp_path), cwd=str(tmp_path))
    got = bgjob.status(row["id"], data_dir=str(tmp_path))
    assert got["sandboxed"] is False
    assert got["sandbox_reason"] == "missing", got.get("sandbox_reason")
