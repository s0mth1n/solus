"""A tool result that was already stubbed keeps the size it reported.

`llm._prune_to_budget` shortens an already-stubbed result to its first
`stub_chars` on every later pass. The number in its marker is the size of the
result the model never saw whole, so it has to come from that marker and not
from measuring the stub: re-measuring rewrites "20000 chars" as the size of
the stub and the one record of what was thrown away is gone.

PINNED AGAINST solus/in-turn-tool-prune. `_prune_to_budget` first exists on
that branch, so on main this test cannot run at all (AttributeError) and its
red there would only say the function is absent. The proof that it tests the
behaviour is the mutation described in the PR: with the marker path replaced
by a re-measure, this test reds.
"""
from solus import llm as L

MARK = "[old result pruned, "
HEAD = "the fare table, first lines "


def _stubbed(size=20000):
    return MARK + f"{size} chars] " + HEAD + "h" * 400


def _turn():
    return [
        {"role": "user", "content": "Task #1: fare\n\nfind the fare"},
        {"role": "tool", "tool_call_id": "c0", "content": _stubbed()},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "web_fetch", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "page " + "z" * 9000},
    ]


def test_a_second_pass_keeps_the_size_the_marker_reported():
    msgs = _turn()
    total = sum(L._msg_tokens(m) for m in msgs)
    sent, _ = L._prune_to_budget(msgs, total, total - 1)
    got = sent[1]["content"]
    assert got.startswith(MARK + "20000 chars] "), (
        "the marker now reports the size of the stub, not the size of the "
        f"result it replaced: {got[:70]!r}")
    assert HEAD in got, "the head of the result was lost on the second pass"
    # the newest result is the tail and is not touched
    assert sent[3]["content"] == msgs[3]["content"]
