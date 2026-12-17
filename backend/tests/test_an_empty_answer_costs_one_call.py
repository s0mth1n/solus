"""An empty answer costs one front call (12-17).

The board carried "the front loop makes TWELVE calls on an empty answer, not
one", measured on a harness with a single provider and script lengths of 1, 2,
6, 12, 24 and a callable that answers empty forever. On main 396d0d61 that is
not what happens: an empty answer reaches the turn as AllProvidersDown
kind="empty", the step loop re-raises it instead of treating it as weather, and
the turn says the empty line once and returns. One call, whichever way the
fixture shapes the empty.

The twelve was the worker's provider waits, each of which re-enters llm.chat
inside the worker - twelve waits, not twelve front re-entries - fixed on
solus/empty-answer-is-not-a-rate-limit (e4d38fc4).

This is a bound, not a timing number: it cannot move unless someone changes
the ladder, which is exactly what a test should notice.
"""
import asyncio

from test_core import make_app, run


def _count_calls(app):
    calls = []
    real = app.llm.chat

    async def counting(*a, **k):
        calls.append(1)
        return await real(*a, **k)
    app.llm.chat = counting
    return calls


def _run_empty(tmp_path, script):
    app, srv = make_app(str(tmp_path), script)
    calls = _count_calls(app)
    rows = []
    real = app.trace
    app.trace = lambda e, **f: (rows.append((e, f)), real(e, **f))[1]

    async def go():
        await app.handle({"text": "what is the capital of France",
                          "message_id": 1})
    run(asyncio.wait_for(go(), 60))
    said = [t for k, t in app.tg.sent if k == "text"]
    srv.stop()
    return calls, [e for e, _ in rows], said


def test_an_empty_answer_is_one_call_and_one_line(tmp_path):
    calls, events, said = _run_empty(
        tmp_path, {"front": [{"content": ""} for _ in range(30)],
                   "worker": []})
    assert len(calls) == 1, calls
    assert events.count("turn_empty_answer") == 1, events
    assert not [e for e in events if "retry" in e], events
    assert len([t for t in said if "answered nothing" in t]) == 1, said


def test_a_callable_that_answers_empty_forever_is_still_one_call(tmp_path):
    """The shape the harness used: the fixture cannot be the thing that makes
    the count, so the callable answers empty for every call it is given."""
    calls, events, _said = _run_empty(
        tmp_path, {"front": [lambda body: {"content": ""}], "worker": []})
    assert len(calls) == 1, calls
    assert events.count("turn_empty_answer") == 1, events
