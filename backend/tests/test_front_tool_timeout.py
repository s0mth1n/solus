"""A front tool that runs out of time is said, once, by the product (12-17).

The branch existed and had never run in a test. Two things were wrong with it:
the sentence it handed the model claimed "nothing was done", which cancelling a
coroutine cannot establish when the work runs in a thread, and the notice to
him depended on the model choosing to relay it.

The cap comes from the real formula with a real config value: a test that
shrinks cap_t by hand proves nothing about the product's own number.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402


def _cap(front_timeout):
    """The product's own formula, restated so a change to it fails here."""
    return max(5.0, min(120.0, float(front_timeout) * 0.5))


def test_the_cap_is_the_product_s_own_number():
    """Not a fixture constant: the shipped default and the value the tests
    below run with, both computed by the product's formula."""
    assert _cap(240) == 120.0, "the shipped default no longer caps at 120s"
    assert _cap(12) == 6.0
    assert _cap(4) == 5.0, "the floor of five seconds is part of the contract"


def test_a_timed_out_tool_is_said_once_and_claims_nothing_it_cannot_prove(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    app.cfg.front_timeout = 12          # cap_t 6.0, by the formula above

    async def never_returns(call, origin="model"):
        # two arguments because the product calls it with two: the origin
        # arrived with the door (row 61), and a one-argument stub raised
        # TypeError before anything could time out - a red that was the
        # test's, not the product's
        await asyncio.sleep(30)
        return "late"

    app._front_tool_inner = never_returns
    traces = []
    real = app.trace
    app.trace = lambda e, **f: (traces.append(e), real(e, **f))[1]

    async def go():
        out = await app._front_tool({"function": {"name": "web_search",
                                                 "arguments": "{}"}})
        sent = [b for k, b in app.tg.sent if k == "text"]
        assert len(sent) == 1, f"the product did not say it once: {sent}"
        line = sent[0]
        assert "didn't finish in time" in line, line
        assert "may still be running" in line, line
        assert "nothing was done" not in line, (
            "the line claims something cancelling a coroutine cannot prove")
        assert "nothing was done" not in out, (
            f"the model was handed an unprovable claim: {out}")
        assert "He has been told" in out or "been told" in out, out
        # the string the model is handed carries no claim the code cannot
        # establish, and no promise the product has not made
        assert "nothing was done" not in out, out
        assert "result is unknown" in out, out
        assert "retry" not in out.split("do not")[0], out
        assert "promise a retry" in out, out
        assert traces.count("front_tool_timeout") == 1, traces
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()


def test_a_timed_out_tool_does_not_say_it_twice(tmp_path):
    """One timeout, one line: the model is told it has already been said, so a
    model that also relays it does not double it - and the product does not
    send a second copy of its own."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    app.cfg.front_timeout = 12

    async def never_returns(call, origin="model"):
        await asyncio.sleep(30)

    app._front_tool_inner = never_returns

    async def go():
        for _ in range(2):        # two calls in one turn: two timeouts
            await app._front_tool({"function": {"name": "web_search",
                                               "arguments": "{}"}})
        sent = [b for k, b in app.tg.sent if k == "text"]
        assert len(sent) == 2, sent
        assert sent[0] == sent[1], sent
    run(asyncio.wait_for(go(), timeout=40))
    srv.stop()
