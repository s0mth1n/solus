"""Row 2: a long front turn summarises its middle instead of losing half.

Measured before this: on a context-too-long error the front loop ran
`msgs[:1] + msgs[len(msgs) // 2:]`, which keeps the system prompt and
whatever happens to be in the second half. On a long turn the ask he made
sits early, so it was dropped first and the turn carried on working on
steps whose question was gone.
"""
import asyncio
import json


def _turn(history=30, steps=24):
    """system + history + the ask + a long run of tool exchanges."""
    msgs = [{"role": "system", "content": "you are Solus. " * 40}]
    for i in range(history):
        msgs.append({"role": "user" if i % 2 == 0 else "assistant",
                     "content": f"history {i} " + "x" * 200})
    ask = "book the 6pm slot for mom's flight to delhi"
    msgs.append({"role": "user", "content": ask})
    for i in range(steps):
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": f"c{i}", "type": "function",
                                     "function": {"name": "web_search",
                                                  "arguments": json.dumps(
                                                      {"query": f"q{i}"})}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": "result " + "y" * 400})
    return msgs, ask


def test_the_trim_keeps_the_ask():
    from stick.agent import Stick
    msgs, ask = _turn()
    out = Stick._front_trim(msgs)
    assert out[0]["role"] == "system"
    assert any(ask in (m.get("content") or "") for m in out), \
        "the trim dropped the ask this turn is working on"
    assert len(out) < len(msgs)


def test_the_summary_replaces_the_middle_and_keeps_the_ask():
    from stick import compact
    msgs, ask = _turn()

    async def summarize(prompt):
        return "## Goal\nbook the 6pm slot\n## Done\nsearched\n" + "z" * 80
    out, did = asyncio.run(compact.compact_turn(msgs, 8000, summarize))
    assert did is True
    assert out[0]["role"] == "system"
    assert any(ask in (m.get("content") or "") for m in out)
    assert any("summarised to fit the context" in (m.get("content") or "")
               for m in out)
    assert len(out) < len(msgs)


def test_the_worker_split_is_not_used_for_a_front_turn():
    """The worker split protects the FIRST user message; on a front
    transcript that is old history, not the ask."""
    from stick import compact
    msgs, ask = _turn()
    head, _middle, _tail = compact.split(msgs, 8000)
    assert not any(ask in (m.get("content") or "") for m in head), \
        "this test is only meaningful if the worker split loses the ask"
    head2, _m2, _t2 = compact.split_turn(msgs, 8000)
    assert any(ask in (m.get("content") or "") for m in head2)


def test_a_front_turn_that_hits_the_cap_keeps_the_ask(tmp_path):
    """The behaviour, through the loop itself.

    A turn that has already run several steps, then hits the context cap:
    the ask sits before the halfway point by then, which is exactly the
    shape the old trim (`msgs[:1] + msgs[len(msgs) // 2:]`) dropped first."""
    from tests.test_core import make_app, run
    from stick.llm import _ContextTooLong
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 6,
                                   "memory": [{"content": "NOTHING"}] * 6,
                                   "quick": [{"content": "ok"}] * 6})
    try:
        seen = []

        async def flaky(msgs, **kw):
            seen.append([dict(m) for m in msgs])
            n = len(seen)
            if n <= 6:
                return {"role": "assistant", "content": "",
                        "tool_calls": [{"id": f"c{n}", "type": "function",
                                        "function": {
                                            "name": "task_status",
                                            "arguments": json.dumps(
                                                {"which": f"q{n}"})}}]}
            if n == 7:
                raise _ContextTooLong("context too long")
            return {"role": "assistant", "content": "Booked.",
                    "tool_calls": []}
        from stick import tools
        app._front_ctx = tools.ToolContext(app.cfg, app.store)
        app.llm.chat = flaky
        # the summariser, on the real path: counted, and it answers properly
        calls = []

        async def summariser(prompt):
            calls.append(prompt)
            return ("## Goal\nbook the 6pm slot for mom\n## Done\n"
                    "searched the flights\n" + "z" * 80)
        app._summarize_light = summariser
        ask = "book the 6pm slot for mom's flight to delhi"
        run(app._front_loop_raw(ask, False))
        assert len(seen) >= 8, f"the turn stopped after {len(seen)} calls"
        after = " ".join((m.get("content") or "") for m in seen[7])
        assert ask in after, "the retry ran without the ask it was working on"
        # and the retry must actually be smaller: the same oversized prompt
        # three times over is the failure this row is about, and "nothing was
        # dropped" is not the same promise as "the ask survives a trim"
        assert len(seen[7]) < len(seen[6]), (
            f"the retry carried {len(seen[7])} messages after a cap on "
            f"{len(seen[6])}: nothing was trimmed")
        # and the middle was SUMMARISED, not merely dropped: on the real path
        # the window handed to split_turn must be carved from the prompt the
        # provider just called too long, or there is no middle and the
        # summariser is never reached
        assert calls, ("the summariser never ran on the cap path: the window "
                       "still came from the config")
        assert any("summarised to fit the context"
                   in (m.get("content") or "") for m in seen[7]), seen[7]
    finally:
        srv.stop()

def test_the_trim_drops_on_the_cap_shape():
    """system, the ask, then tool exchanges: the ask is the FIRST non-system
    message, which is a front turn's normal shape and the shape where a trim
    built on the slice between head and ask drops nothing at all."""
    from stick.agent import Stick
    msgs, ask = _turn(history=0)
    out = Stick._front_trim(msgs)
    assert len(out) < len(msgs), (
        f"the trim kept all {len(msgs)} messages: nothing was dropped")
    assert any(ask in (m.get("content") or "") for m in out)
    assert out[0]["role"] == "system"

def test_the_cap_path_summarises_rather_than_trusting_the_estimate():
    """The provider raising the cap IS the measurement: a local estimate that
    says the prompt fits must not skip the summary, or the middle is dropped
    instead of summarised and the retry loses what the turn had learned."""
    from stick.agent import Stick
    msgs, ask = _turn(history=0)
    calls = []

    async def summarize(prompt):
        calls.append(prompt)
        return "## Goal\nbook the slot\n## Done\nsearched\n" + "z" * 80

    class Self:
        _summarize_light = staticmethod(summarize)

        def trace(self, *a, **k):
            pass

    out = asyncio.run(Stick.compact_front_midturn(Self(), msgs, 8000))
    assert calls, "the summariser never ran: the local estimate was trusted"
    assert any("summarised to fit the context" in (m.get("content") or "")
               for m in out)
    assert any(ask in (m.get("content") or "") for m in out)
    assert len(out) < len(msgs)

def test_a_tail_bound_carves_a_middle_out_of_a_system_heavy_prompt():
    """The cap shape: the prompt is mostly system prompt, so the tail share of
    any window is larger than everything after the ask, the tail takes it all
    and the middle is empty. A bound on how many messages stay verbatim is
    what leaves something to summarise."""
    from stick import compact
    msgs, ask = _turn(history=0, steps=6)
    _h, middle, _t = compact.split_turn(msgs, 8000)
    assert middle == [], "this test is only meaningful if the budget takes it all"
    _h2, middle2, tail2 = compact.split_turn(msgs, 8000, tail_max=4)
    assert len(middle2) >= 4, middle2
    assert len(tail2) <= 4
