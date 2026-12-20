"""A call that failed is not a repeat: the retry has to run.

The front's RepeatGuard refuses an identical name+args call inside one turn and
hands the model "Same call as before; the result has not changed." That is true
of a call that returned something. After a failure it is false: the tool said
what was wrong, nothing was done, and a verbatim retry can succeed - a lock, a
timeout, a store that was busy. The guard never looked at the earlier outcome,
so a model doing the reasonable thing was told a result it never got and the
turn broke on it (front_repeat_break).
"""
from test_core import make_app, run

# a call that fails every time it runs: memory_update with no text
BAD = ("memory_update", {"new": ""})
REFUSAL = "the result has not changed"


def _traces(app):
    seen = []
    app.trace = lambda ev, **kw: seen.append((ev, kw))
    return seen


def _tool_said(srv):
    """Every tool result the model was actually handed."""
    out = []
    for body in srv.requests:
        for m in body.get("messages") or []:
            if m.get("role") == "tool":
                out.append(str(m.get("content") or ""))
    return out


def test_a_retry_after_a_failed_call_actually_runs(tmp_path):
    app, srv = make_app(tmp_path, [{"tool_calls": [BAD, BAD]},
                                   {"content": "done"}])
    seen = _traces(app)
    try:
        run(app.handle({"text": "remember who i am", "message_id": 1}))
        said = _tool_said(srv)
    finally:
        srv.stop()
    ran = [kw for ev, kw in seen if ev == "tool_call"]
    assert len(ran) == 2, ran                      # the second call ran
    assert all(kw.get("ok") is False for kw in ran), ran
    assert not any(ev == "front_repeat_break" for ev, _ in seen), seen
    # and the model was never handed the sentence about a result it never got
    assert not any(REFUSAL in s for s in said), said


def test_a_repeat_after_a_success_is_still_refused(tmp_path):
    """The guard still does its job: a call that worked and comes back
    unchanged is not run a second time."""
    good = ("memory_update", {"new": "Tester, 19, Exampletown."})
    app, srv = make_app(tmp_path, [{"tool_calls": [good, good]},
                                   {"content": "done"}])
    seen = _traces(app)
    try:
        run(app.handle({"text": "remember who i am", "message_id": 1}))
        said = _tool_said(srv)
    finally:
        srv.stop()
    ran = [kw for ev, kw in seen if ev == "tool_call"]
    assert len(ran) == 1, ran                      # the duplicate was refused
    assert any(REFUSAL in s for s in said), said   # and said so
    assert app.store.kv_get("core_memory", "").startswith("Tester"), \
        app.store.kv_get("core_memory", "")
