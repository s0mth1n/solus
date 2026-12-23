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
from stick import bgjob, shellrun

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
    """The bucket is coarser than the thing it describes. sandbox_kind folds
    probe_no_write, probe_workspace_unwritable, probe_no_proc_failed and
    probe_leaked into "ran", and one sentence for all four told him the
    sandbox leaked when the boundary had held and a write had not landed -
    which is his box's verdict, probe_no_write."""
    kinds = ("off", "launcher_missing", "not_executable", "probe_no_write",
             "probe_workspace_unwritable", "probe_no_proc_failed",
             "probe_leaked", "probe_timeout")
    sentences = {}
    for kind in kinds:
        note = _note(sandboxed=False, sandbox_reason=kind)
        assert "Ran inside the sandbox" not in note
        line = [l for l in note.splitlines() if "sandbox" in l][0]
        sentences[kind] = line
    assert len(set(sentences.values())) == len(kinds), sentences

    # the leak sentence belongs to the measured leak alone
    assert "did not hold" in sentences["probe_leaked"]
    for other in ("probe_no_write", "probe_workspace_unwritable",
                  "probe_no_proc_failed"):
        assert "did not hold" not in sentences[other], sentences[other]
    assert "scratch folder" in sentences["probe_no_write"]
    assert "your folder" in sentences["probe_workspace_unwritable"]
    assert "/proc" in sentences["probe_no_proc_failed"]
    assert "no sandbox program" in sentences["launcher_missing"]
    assert "cannot be run" in sentences["not_executable"]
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
    # the raw reason, not the bucket: the sentence depends on which it is
    assert got["sandbox_reason"] == "not_executable", got.get("sandbox_reason")


def test_start_pins_probe_no_write_through_start(tmp_path, monkeypatch):
    """The reason his box actually returns, driven through start() rather than
    by calling render() with a hand-made dict: probe_no_write is the one that
    must never borrow the leak sentence."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "probe_no_write",
                                 "launcher": "/bin/bwrap"})
    row = bgjob.start("echo hi", data_dir=str(tmp_path), cwd=str(tmp_path))
    got = bgjob.status(row["id"], data_dir=str(tmp_path))
    assert got["sandboxed"] is False
    assert got["sandbox_reason"] == "probe_no_write"
    note = bgjob.render(got)
    assert "scratch folder" in note
    assert "did not hold" not in note




def _no_ladder(monkeypatch):
    """A box with no confinement rung at all (12-19): bubblewrap, landlock and
    firejail all unavailable, so "this box cannot confine a job" is the fact
    these tests are about. Without this, a box where landlock proves confines
    the job and the refusal is rightly not the answer."""
    from stick import confinement, landlock, sandbox as sb
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0, "why": ""})
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "not attempted"})

    def _gone(*a, **k):
        raise sb.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(sb, "resolve_launcher", _gone)
    confinement.reset()


def test_a_required_sandbox_refuses_the_job_instead_of_running_it(
        tmp_path, monkeypatch):
    """shell_sandbox_required was accepted by start() and never read, so the
    setting refused a command in the turn and let a job run unconfined."""
    _no_ladder(monkeypatch)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "probe_no_write",
                                 "launcher": "/bin/bwrap"})
    rec = bgjob.start("echo should-not-run", data_dir=str(tmp_path),
                      cwd=str(tmp_path), require=True)
    assert rec.get("refused"), rec
    assert "didn't start" in rec["refused"]
    # THE LADDER'S OWN SENTENCE (12-19): on a box where all three rungs were
    # tried, the refusal names them rather than only bubblewrap's label -
    # "the sandbox cannot write its own scratch folder" is a bubblewrap fact
    # and says nothing about the two rungs under it.
    assert "bubblewrap" in rec["refused"] and "landlock" in rec["refused"], rec
    assert "Nothing was started" in rec["refused"]
    # THE REFUSAL CARRIES THE REASON, NOT THE NOTE'S SENTENCE (main 12-16).
    # "Ran without the sandbox ... so this job did not run confined. Nothing
    # was started." contradicts itself: one clause reports a run, the next
    # denies one. The reason alone is what belongs in a refusal.
    assert "Ran without the sandbox" not in rec["refused"]
    assert "did not run confined" not in rec["refused"]
    assert not bgjob.listing(str(tmp_path)), bgjob.listing(str(tmp_path))


def test_the_tool_returns_the_refusal_to_him(tmp_path, monkeypatch):
    """What he reads: the tool answer, not the record. With the setting on and
    no provable sandbox, start_command refuses in his words and lists no job."""
    from test_background import _tool
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    app.cfg.shell_sandbox_required = True
    _no_ladder(monkeypatch)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "probe_no_write",
                                 "launcher": "/bin/bwrap"})
    out = _tool(app, "start_command", {"command": "echo should-not-run"})
    srv.stop()
    assert "didn't start" in out
    assert "Nothing was started" in out
    assert "started #" not in out
    assert "Ran without the sandbox" not in out


def test_an_unknown_confinement_does_not_also_claim_access():
    """Two clauses end "so nothing is known about confinement here". Adding
    "so the command had my own access" to those asserts the access right after
    admitting the confinement is unknown."""
    for kind in ("probe_self_contradiction", "probe_could_not_run"):
        note = _note(sandboxed=False, sandbox_reason=kind)
        assert "my own access" not in note, note
        assert "Ran without the sandbox" in note
        assert "nothing is known about confinement" in note


def test_a_clause_naming_a_program_keeps_its_capitals(tmp_path, monkeypatch):
    """str.capitalize() lowercases the rest, so the first clause naming a
    program or an env var would reach him mangled."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "probe_failed",
                                 "launcher": "/bin/bwrap"})
    monkeypatch.setitem(bgjob._WHY_ONLY, "probe_failed",
                        "the NIM sandbox could not be started")
    rec = bgjob.start("echo hi", data_dir=str(tmp_path), cwd=str(tmp_path),
                      require=True)
    assert "NIM" in rec["refused"], rec["refused"]


def test_every_clause_that_admits_the_unknown_stands_alone():
    """Checked over the whole table, not one reason at a time: a clause that
    says nothing is known must never be followed by a claim about the access,
    and a reason added later must not be able to land on the wrong side. The
    gate proved the gap by adding such a reason and watching all nine stay
    green."""
    wrong = [kind for kind, clause in bgjob._WHY_ONLY.items()
             if "nothing is known" in clause
             and kind not in bgjob._STANDS_ALONE]
    assert wrong == [], wrong


def test_a_job_the_landlock_wall_held_says_inside_and_never_my_access():
    """WHY (main 12-19): with no bubblewrap the ladder holds a job in the
    landlock wall and the row says so ("confinement": "landlock",
    "landlocked": True), but render read only "sandboxed" (bwrap) and told
    him the job "had my own access". A lower rung is still the sandbox."""
    note = _note(sandboxed=False, sandbox_reason="launcher_missing",
                 confinement="landlock", landlocked=True)
    assert "Ran inside the sandbox" in note, note
    assert "landlock" in note, note
    assert "my own access" not in note and "without the sandbox" not in note
    note = _note(sandboxed=False, sandbox_reason="launcher_missing",
                 confinement="firejail", landlocked=False)
    assert "Ran inside the sandbox" in note and "firejail" in note, note
    # the honest last rung still says nothing held it, and a landlock rung
    # whose wall never went up is not called confined
    for row in ({"confinement": "unconfined", "landlocked": False},
                {"confinement": "landlock", "landlocked": False}):
        note = _note(sandboxed=False, sandbox_reason="launcher_missing", **row)
        assert "Ran inside the sandbox" not in note, (row, note)
        assert "without the sandbox" in note, (row, note)
