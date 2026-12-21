"""`/context` measures the next turn here, with no model call (find 18).

Ported shape, read at hermes-agent f19ebcf
(apps/docs/content/en/reference/slash-commands.md, `/context [all]`): a
per-category estimate of the prompt - system, tools, rules, skills, memory,
conversation - against the model window, "read-only and computed locally - no
LLM call, no prompt-cache impact", with the messaging form a usage gauge plus a
plain-text category table.

Both directions are pinned: the breakdown names every category and reaches the
owner without a model call, and when no provider declares a window it says it
cannot size one rather than printing a percentage against a number it does not
have.
"""
import asyncio

from evals.behaviour import Door


def _say(text, window=None):
    out = {}

    async def go():
        async with Door({"front": [{"content": "x"}], "worker": []}) as d:
            if window is not None:
                for p in d.app.cfg.providers:
                    p.context = window
            # plain words, answered locally (F, 12-21): agent._CONTEXT_PLAIN
            # measures the next turn here, so asking costs no model call
            await d.say(text)
            out["said"] = d.last()
            out["model_calls"] = len(d.srv.requests)

    asyncio.run(go())
    return out


def test_context_is_counted_here_with_no_model_call():
    got = _say("context", window=8000)
    said = got["said"]
    for word in ("Context:", "system", "tools", "rules", "memory",
                 "conversation", "free"):
        assert word in said, (word, said)
    assert "of 8000 tokens" in said, said
    assert "no model call" in said, said
    # the point of the command: it costs nothing to ask
    assert got["model_calls"] == 0, got["model_calls"]


def test_the_alias_is_the_same_command():
    got = _say("ctx", window=8000)
    assert "Context:" in got["said"], got["said"]
    assert got["model_calls"] == 0


def test_an_unknown_window_is_said_plainly():
    got = _say("context")
    said = got["said"]
    assert "can't size the window" in said, said
    assert "tokens" in said, said
    assert got["model_calls"] == 0


def test_the_categories_add_up_to_the_total():
    """The table is a measurement, not decoration: the parts sum to the line
    above them, so a reader can trust the split."""
    got = _say("context", window=8000)
    said = got["said"]
    total = int(said.split("about ")[1].split(" of ")[0])
    parts = 0
    for line in said.splitlines():
        bits = line.split()
        if len(bits) == 2 and bits[0] in ("system", "tools", "rules",
                                          "memory", "conversation"):
            parts += int(bits[1])
    assert parts == total, (parts, total, said)
