"""A tool call written as text never reaches the owner (COMPARISON copy
candidates: mika detect_prose_style_tool_call, PR #680 for #569).

Shown as prose, `search_memory({"query": ...})` reads to him as a broken
sentence and to the record as a reply - the product cannot tell "nothing to
say" from "something went wrong", which is the shape of every defect this
session has found.

Gated on the tools the turn offered: a code example in an explanation that
mentions an identifier which is not a tool is left alone.
"""
import asyncio

from stick import leakguard
from test_core import make_app, run

TOOLS = {"search_memory", "shell", "remember"}


def test_a_prose_call_is_detected_only_for_a_registered_tool():
    assert leakguard.prose_tool_call('search_memory({"query": "x"})', TOOLS) \
        == "search_memory"
    assert leakguard.prose_tool_call('search_memory( {"query": "x"} )', TOOLS) \
        == "search_memory"
    assert leakguard.prose_tool_call('my_function({"x": 1})', TOOLS) is None
    assert leakguard.prose_tool_call('call search_memory({"query": "x"}) '
                                     'from your code', set()) is None


def test_leaked_markup_is_detected():
    assert leakguard.leaked_markup('done </tool_call>') == "</tool_call>"
    assert leakguard.leaked_markup('a normal reply') is None


def test_the_owner_never_receives_a_prose_tool_call(tmp_path):
    """The wiring, driven through the real front door with the app's own fake
    transport. An earlier version of this test replaced app.tg with a partial
    fake, the turn broke on a missing method, and the assertion passed on the
    generic failure line - a check that could not fail. This one reads the
    texts the product actually sent."""
    leaked = 'recall({"query": "boiler"})'
    app, srv = make_app(tmp_path, {"front": [
        {"content": leaked},
        {"content": "The boiler service is booked for 12 March."}]})
    traces = []
    real = app.trace
    app.trace = lambda ev, **kw: (traces.append(ev), real(ev, **kw))[1]
    run(asyncio.wait_for(app.handle({"text": "when is the boiler service?",
                                     "message_id": 1}), timeout=30))
    srv.stop()
    sent = [b for k, b in app.tg.sent if k == "text"]
    blob = " ".join(sent)
    assert sent, "nothing was sent at all"
    assert 'recall({"query"' not in blob, blob[:400]
    assert "tool_call_leak_suppressed" in traces, traces
    assert "Something broke on my side" not in blob, blob[:400]
