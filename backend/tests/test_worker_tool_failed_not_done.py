"""A step the framework saw fail is not a done run.

Row 33 of docs/COMPARISON.md: the validated-status shape we were behind on is
a framework-owned terminal state, not a reporting policy. The file half landed
12-16 (a claimed artefact that is missing is caught). What was still open is a
tool step that failed while the worker still called itself done: the child's
closing "STATUS: DONE" was the only word on it, and the runner had the record
of its own tool calls the whole time.

Ported shape: HKUDS/nanobot agent/subagent.py - the runner carries its own
state and stop reason into the announcement (_SubagentOutcome, the mapping at
the tail of _run_admitted_subagent), so a child the framework saw fail cannot
be announced as done.

Both directions are pinned: a failure the worker retried successfully changes
nothing; an unrecovered failure is NAMED in the report, in his words, and kept
on the record.

THE STATUS WORD MOVED, THE HONESTY DID NOT (12-18). This file used to assert
that an unrecovered failure lowered the run to partial. The seal decides
differently and better: a run that has its answer is done, and the step that
did not run is said at the end of the report and kept on the record. What must
never happen is a done that hides the failure, so the test pins the sentence
and the record rather than the status word.
"""
from test_core import make_app, run


def _drive(app, tid, title="build the script", brief="make it and check it"):
    async def go():
        await app._worker_run(tid, title, brief)
        return await app.results.get()
    return run(go())


def _status(app, tid):
    return app.store.db.execute(
        "SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()["status"]


def _outcome(app, tid):
    import json
    return json.loads(app.store.kv_get(f"task_outcome:{tid}") or "{}")


def test_a_failed_step_never_recovered_is_named_and_kept_on_the_record(tmp_path):
    script = {"worker": [
        {"tool_calls": [("read_file", {"path": "out/missing.txt"})]},
        {"content": "all done here.\n\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("build the script", "make it and check it")
    res = _drive(app, tid)
    # the answer is there, so the run is done - and he still gets the words
    # the worker wrote
    assert res["ok"], res
    assert res["text"], res
    told = [t for k, t in app.tg.sent if k == "text"]
    assert told, app.tg.sent
    # THE STEP IS SAID, IN HIS WORDS (12-18): "did not run" and the phrase he
    # could act on, not the tool's internal name
    assert any("One step did not run: reading the file" in t for t in told), \
        told
    assert not any("read_file" in t for t in told), told
    # AND THE RECORD KEEPS THE REFUSAL, where the report alone cannot be
    # relied on to carry it
    out = _outcome(app, tid)
    assert out.get("stop_reason") == "tool_failed", out
    assert "read_file" in (out.get("failed_tools") or []), out
    assert out.get("state") == "done", out
    assert _status(app, tid) == "done", _status(app, tid)
    srv.stop()


def test_a_failure_the_worker_then_got_right_is_still_done(tmp_path):
    script = {"worker": [
        {"tool_calls": [("read_file", {"path": "out/missing.txt"})]},
        {"tool_calls": [("write_file", {"path": "out/x.py",
                                        "content": "print(1)"})]},
        {"tool_calls": [("read_file", {"path": "out/x.py"})]},
        {"content": "the script is there and reads back.\n\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("build the script", "make it and check it")
    res = _drive(app, tid)
    assert res["ok"]
    assert _status(app, tid) == "done", _status(app, tid)
    assert _outcome(app, tid).get("stop_reason") != "tool_failed", \
        _outcome(app, tid)
    srv.stop()


def test_a_run_with_no_failures_is_unchanged(tmp_path):
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "out/x.py",
                                        "content": "print(1)"})]},
        {"tool_calls": [("read_file", {"path": "out/x.py"})]},
        {"content": "wrote it and read it back.\n\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("build the script", "make it and check it")
    res = _drive(app, tid)
    assert res["ok"]
    assert _status(app, tid) == "done", _status(app, tid)
    srv.stop()
