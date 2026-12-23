"""Row 2: a long tool loop on a small window keeps what it is working on.

Measured on main (12-19) with a scripted loop of 30 steps on an 8k window:

- From the second compaction on, the middle begins with the previous
  checkpoint. It was skipped as synthetic by the verbatim section and cut to
  500 characters as an ordinary user line by the renderer, so the owner's note
  ("when the fare is above Rs 9,000 ... ask me first") was gone from the
  transcript by the second pass, and the second summary's prompt never saw the
  Facts (a PNR) the first one kept.
- On the send path, tool results in the last six messages were kept whatever
  they weighed. Three rounds of a 20k-character page overflow 8k, so the trim
  dropped whole turns and then cut the largest string, which on a tie is the
  newest: the result the model just asked for came back a quarter of its size
  beside an older page left whole, and a step later it was out of the request.

The summariser here is a stub, so these prove what reaches it and what
survives by code, not the quality of a model's summary.
"""
import asyncio

from stick import compact as C
from stick import llm as L
from stick.dream import fold_steps

NOTE = ("also, when the fare is above Rs 9,000 do not book it, "
        "ask me first")
PNR = "QX7RTL"
# the marker compact.compact writes, spelled out so a red here is behaviour
CHECKPOINT = "[earlier steps, summarised to fit the context;"


def _summary(_prompt=""):
    # Facts sit after a long Done, past the old 500-character cut
    return ("## Goal\nfind the fare\n## Done\n" + "fetched a page; " * 60
            + f"\n## Facts\nIndiGo 6E-202 Rs 8,420 PNR {PNR}\n"
            "## Pending\nmore pages\n## Unverified\nNone.")


def _round(msgs, i, big=6000):
    msgs.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{i}", "type": "function",
         "function": {"name": "web_fetch", "arguments": "{}"}}]})
    msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                 "content": f"page {i} " + "z" * big})


def _loop(steps=14, window=8000):
    """The worker's proactive path: compact when the trigger is crossed, at
    most every three steps, with the owner's note arriving at step one."""
    prompts = []

    async def summ(p):
        prompts.append(p)
        return _summary()

    async def run():
        msgs = [{"role": "system", "content": "you are solus"},
                {"role": "user", "content": "Task #1: fare\n\nfind the fare"}]
        last, passes = -99, 0
        for s in range(steps):
            if s == 1:
                msgs.append({"role": "user", "content": NOTE})
            if C.needs_compaction(msgs, window) and s - last >= 3:
                last = s
                msgs, did = await C.compact(msgs, window, summ)
                passes += did
            _round(msgs, s)
        return msgs, passes
    msgs, passes = asyncio.run(run())
    return msgs, passes, prompts


def test_his_words_survive_a_second_compaction():
    msgs, passes, _ = _loop()
    assert passes >= 3, f"the loop should compact repeatedly: {passes}"
    text = "\n".join(str(m.get("content")) for m in msgs)
    assert NOTE in text, "the owner's note was lost after the first pass"
    note = next(m["content"] for m in msgs
                if str(m.get("content")).startswith(CHECKPOINT))
    # still under his heading, with the override line last
    assert note.index(C.VERBATIM_HEADING) < note.index(NOTE) \
        < note.index(C.OVERRIDE_LINE)


def test_the_next_summary_sees_the_previous_facts():
    _, _, prompts = _loop()
    assert len(prompts) >= 2
    for p in prompts[1:]:
        assert PNR in p, ("the previous checkpoint reached the summariser "
                          "cut before its Facts")
        assert "Previous checkpoint" in p


def test_carried_words_stay_newest_first():
    """A note that arrives after the first checkpoint is newer than the
    words that checkpoint carries, so it is quoted ahead of them."""
    old = {"role": "user", "content":
           CHECKPOINT + " trust the Facts]\n" + _summary() + "\n\n"
           + C.VERBATIM_HEADING + "\n> the older ask\n\n" + C.OVERRIDE_LINE}
    middle = [old, {"role": "user", "content": "the newer ask"}]
    got = C._his_words(middle)
    assert got == ["> the newer ask", "> the older ask"]


def _small_window_turn():
    msgs = [{"role": "system", "content": "you are solus " + "s" * 2000},
            {"role": "user", "content": "Task #1: fare\n\nfind the fare"},
            {"role": "user", "content": CHECKPOINT + " trust]\n"
             + _summary()}]
    for i in range(3):
        _round(msgs, i, big=20000)
        if i == 0:
            msgs.append({"role": "user", "content": NOTE})
    return msgs


def test_the_newest_result_stays_whole_and_older_ones_give_way():
    msgs = _small_window_turn()
    sent, dropped = L._fit_messages(fold_steps(msgs, 8, 400), [], 1024,
                                    8000, pin_head=True)
    newest = msgs[-1]["content"]
    assert any(m.get("content") == newest for m in sent), \
        "the result the model just asked for was cut or dropped"
    assert dropped == 0, "a whole turn went while old tool output was whole"
    olds = [m for m in sent if m.get("role") == "tool"][:-1]
    assert olds and all(m["content"].startswith("[old result pruned")
                        for m in olds)
    # the brief, the checkpoint and his note are not tool output
    contents = [m.get("content") for m in sent]
    assert msgs[1]["content"] in contents and NOTE in contents
    assert any(str(c).startswith(CHECKPOINT) for c in contents)
    assert sum(L._msg_tokens(m) for m in sent) <= 8000 - 1024


def test_a_parallel_batch_is_the_tail_whole():
    """The tail is the batch being answered, not one message: two results of
    one call round both stay whole."""
    msgs = _small_window_turn()[:3]
    _round(msgs, 0, big=12000)
    msgs.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": f"p{k}", "type": "function",
         "function": {"name": "web_fetch", "arguments": "{}"}}
        for k in range(2)]})
    for k in range(2):
        msgs.append({"role": "tool", "tool_call_id": f"p{k}",
                     "content": f"part {k} " + "y" * 9000})
    sent, _ = L._fit_messages(msgs, [], 1024, 8000, pin_head=True)
    got = [m["content"] for m in sent if m.get("role") == "tool"]
    assert got[-2:] == [msgs[-2]["content"], msgs[-1]["content"]]
    assert got[0].startswith("[old result pruned")
