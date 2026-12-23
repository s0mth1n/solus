"""A resumed run never replays an outbound call it may already have made.

The handoff-compaction row's safety property, stated and enforced: a
checkpoint can be written between issuing a call that reaches someone else and
hearing its result, and the resume used to sanitise that call away silently
(an assistant whose tool_calls got no result loses them) and say only "steps
already done are done, never redo them". A model reading that has no way to
know which step was in flight, so the natural move is to do it again - and a
second mail_send is a second message to a real person.
"""
import json

from test_core import make_app


def run(c):
    import asyncio
    return asyncio.run(c)


def _tree(tid, tool="mail_send"):
    return [
        {"role": "user", "content": "Task #%d: write to Priya" % tid},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": tool,
                                      "arguments": json.dumps(
                                          {"to": "priya", "text": "hi"})}}]},
    ]


def _ckpt_with_inflight(tid, tool="mail_send", msgs=None):
    """The checkpoint as the worker now writes it: a structure with fields,
    which is what the resume reads (a bare tree is refused - see
    test_resume_refuses_bad_checkpoint.py)."""
    from stick import checkpoint
    return json.dumps(checkpoint.build(tid, _tree(tid, tool)
                                       if msgs is None else msgs))


def test_the_resume_note_names_the_call_that_may_have_happened(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
        app.store.kv_set(f"task_ckpt_{tid}", _ckpt_with_inflight(tid))
        seen = []

        async def scripted(msgs, **kw):
            seen.append([dict(m) for m in msgs])
            return {"role": "assistant", "content": "done", "tool_calls": []}
        app.llm.chat = scripted
        run(app._worker_run(tid, "Write to Priya", "say hi to priya"))
        first = " ".join(str(m.get("content") or "") for m in seen[0])
        assert "resumed after a restart" in first, first
        assert "may already have happened" in first, first
        assert "mail_send" in first, first
        assert "Never repeat one" in first, first
    finally:
        srv.stop()


def test_a_finished_call_is_not_named(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Write to Priya", "say hi to priya")
        msgs = _tree(tid)
        msgs.append({"role": "tool", "tool_call_id": "c1",
                     "content": "sent"})
        app.store.kv_set(f"task_ckpt_{tid}", _ckpt_with_inflight(tid,
                                                                 msgs=msgs))
        seen = []

        async def scripted(m, **kw):
            seen.append([dict(x) for x in m])
            return {"role": "assistant", "content": "done", "tool_calls": []}
        app.llm.chat = scripted
        run(app._worker_run(tid, "Write to Priya", "say hi to priya"))
        first = " ".join(str(m.get("content") or "") for m in seen[0])
        assert "resumed after a restart" in first
        assert "may already have happened" not in first, first
    finally:
        srv.stop()


def test_an_internal_call_in_flight_is_not_called_outbound():
    """A cut between issuing a read and hearing back is not a replay risk:
    naming it would teach the model to distrust steps that are safe."""
    from stick.agent import Stick
    assert Stick._inflight_outbound(_tree(1, tool="web_search")) == []
