"""A checkpoint that does not check out stops the task, and says why.

The bigger half of the resume row. The handoff-compaction design
(troublemaker, docs/handoff-compaction.md, read at 9422453) makes the
continuity checkpoint a schema-validated structure rather than prose, and a
malformed one fails the run explicitly instead of continuing on a half-known
state. Solus's checkpoint was a bare list of messages: no version, no task, no
record of what was in flight, and a resume that caught ValueError and carried
on as though nothing had been saved at all. A tree nothing can check cannot be
told apart from a tree that was rewritten, and the cost of resuming on it is a
second message to a real person.
"""
import json

from test_core import make_app


def run(c):
    import asyncio
    return asyncio.run(c)


def _script(seen):
    async def scripted(msgs, **kw):
        seen.append([dict(m) for m in msgs])
        return {"role": "assistant", "content": "done", "tool_calls": []}
    return scripted


def _tree(tid, tool="mail_send"):
    """The tree a kill can leave behind: one call issued, no result yet."""
    return [
        {"role": "user", "content": "Task #%d: write to Priya" % tid},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": tool,
                                      "arguments": json.dumps(
                                          {"to": "priya", "text": "hi"})}}]},
    ]


def _trace(app):
    try:
        with open(app._log_path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _refused(tmp_path, tid, saved):
    """Drive the resume with this saved state and hand back what happened."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.store.kv_set(f"task_ckpt_{tid}", saved)
        seen = []
        app.llm.chat = _script(seen)
        status, text = run(app._worker_run(tid, "Write to Priya",
                                           "say hi to priya"))
        return {"status": status, "text": text, "seen": seen,
                "trace": _trace(app),
                "row": app.store.task_get(tid)}
    finally:
        srv.stop()


def _assert_refused(got, why):
    assert got["seen"] == [], (
        "the model was handed a saved state nothing could check: %r" % why)
    assert got["status"] == "failed", got["status"]
    assert "did not check out" in got["text"], got["text"]
    assert "Nothing was replayed" in got["text"], got["text"]
    assert "retry" in got["text"], got["text"]
    assert got["row"]["status"] == "failed", got["row"]["status"]
    assert "task_resume_refused" in got["trace"], got["trace"][-400:]


def test_a_checkpoint_from_an_older_build_is_refused_not_resumed(tmp_path):
    """The shape every checkpoint had before this build: a bare list. There
    is no version to read, no task to match, no record of what was in
    flight, and the resume used to catch the parse error and start the task
    again from nothing - which is how a step that already sent something
    gets sent twice."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
    finally:
        srv.stop()
    got = _refused(tmp_path, tid, json.dumps(_tree(tid)))
    _assert_refused(got, "a bare list of messages")


def test_a_checkpoint_for_another_task_is_refused(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
    finally:
        srv.stop()
    from solus import checkpoint
    saved = json.dumps(checkpoint.build(tid + 99, _tree(tid + 99)))
    got = _refused(tmp_path, tid, saved)
    _assert_refused(got, "another task's checkpoint")


def test_a_tool_result_answering_a_call_that_is_not_there_is_refused(tmp_path):
    """A tool row whose call is not in the tree means the tree was rewritten.
    Nothing about the state can be trusted after that, least of all the claim
    that nothing was in flight."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
    finally:
        srv.stop()
    from solus import checkpoint
    msgs = _tree(tid)
    msgs.append({"role": "tool", "tool_call_id": "c9", "content": "sent"})
    saved = json.dumps(checkpoint.build(tid, msgs))
    got = _refused(tmp_path, tid, saved)
    _assert_refused(got, "a result for a call that is not in the tree")
    assert "c9" in got["trace"], got["trace"][-400:]


def test_an_inflight_field_the_tree_does_not_support_is_refused(tmp_path):
    """The field is worth having only if it is held to the tree it describes.
    A checkpoint that says nothing was in flight while its own messages hold
    an unanswered mail_send is exactly the state a replay comes from."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
    finally:
        srv.stop()
    from solus import checkpoint
    ck = checkpoint.build(tid, _tree(tid))
    ck["inflight"] = []
    got = _refused(tmp_path, tid, json.dumps(ck))
    _assert_refused(got, "inflight emptied")
    assert "its own messages say" in got["trace"], got["trace"][-400:]


def test_an_inflight_field_naming_a_call_the_tree_does_not_hold_is_refused(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
    finally:
        srv.stop()
    from solus import checkpoint
    msgs = _tree(tid)
    msgs.append({"role": "tool", "tool_call_id": "c1", "content": "sent"})
    ck = checkpoint.build(tid, msgs)
    ck["inflight"] = ["speak"]
    got = _refused(tmp_path, tid, json.dumps(ck))
    _assert_refused(got, "inflight invented")


def test_a_version_this_build_does_not_read_is_refused(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
    finally:
        srv.stop()
    from solus import checkpoint
    ck = checkpoint.build(tid, _tree(tid))
    ck["version"] = 2
    got = _refused(tmp_path, tid, json.dumps(ck))
    _assert_refused(got, "version 2")


def test_a_checkpoint_that_checks_out_still_resumes(tmp_path):
    """The refusal must not eat the feature: a good checkpoint resumes, and
    the in-flight call still gets its warning."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
        from solus import checkpoint
        app.store.kv_set(f"task_ckpt_{tid}",
                         json.dumps(checkpoint.build(tid, _tree(tid))))
        seen = []
        app.llm.chat = _script(seen)
        run(app._worker_run(tid, "Write to Priya", "say hi to priya"))
        assert seen, "a valid checkpoint must still resume"
        first = " ".join(str(m.get("content") or "") for m in seen[0])
        assert "resumed after a restart" in first, first
        assert "mail_send" in first, first
        assert "task_resume_refused" not in _trace(app)
    finally:
        srv.stop()


def test_the_checkpoint_carries_the_fields_the_resume_reads(tmp_path):
    """The structure itself: version, task, step, when, what was in flight,
    and the tree. A field the resume reads but the checkpoint does not carry
    is a field nothing can check."""
    from solus import checkpoint
    ck = checkpoint.build(7, _tree(7), step=12)
    assert ck["version"] == checkpoint.VERSION
    assert ck["task_id"] == 7
    assert ck["step"] == 12
    assert isinstance(ck["written_at"], float)
    assert ck["inflight"] == ["mail_send"]
    ok, why = checkpoint.check(ck, 7)
    assert why == "" and ok is ck


def test_the_sweep_refuses_it_instead_of_picking_it_up(tmp_path):
    """The second caller. The silence sweep resumes from a checkpoint too, and
    it used to announce "I've picked it up again" before anything had looked
    at the saved state. One rule for every caller: the sweep says the refusal
    and starts nothing."""
    import time
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Tidy up overview", "tidy the notes",
                                    origin_msg=8)
        app.store.kv_set(f"task_ckpt_{tid}", json.dumps(_tree(tid)))
        app.store.db.execute(
            "UPDATE tasks SET status='interrupted', finished=? WHERE id=?",
            (time.time() - 60, tid))
        app.store.db.commit()
        started = []
        app._start_worker = lambda *a, **k: started.append(a)
        run(app._silence_sweep())
        assert started == [], (
            "the sweep started a run on a saved state nothing could check")
        assert app.store.task_get(tid)["status"] == "failed"
        assert "task_resume_refused" in _trace(app)
    finally:
        srv.stop()


def test_boot_does_not_announce_a_resume_it_will_refuse(tmp_path):
    """The third caller. Boot says "Picked up your task from where it
    stopped" before the worker reads the checkpoint; saying that and then
    stopping the task is the sentence standing in for the fact."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya",
                                    origin_msg=8)
        app.store.kv_set(f"task_ckpt_{tid}", json.dumps(_tree(tid)))
        app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                             (tid,))
        app.store.db.commit()
        started = []
        app._start_worker = lambda *a, **k: started.append(a)
        run(app._boot_recovery())
        said = " ".join(t for k, t in app.tg.sent if k == "text").lower()
        assert started == [], "boot resumed a saved state nothing could check"
        assert "picked up" not in said, said
        assert "did not check out" in said, said
        assert app.store.task_get(tid)["status"] == "failed"
    finally:
        srv.stop()
