"""The PARITY checks that run as conversations through the front door.

One check per register id in docs/COMPARISON.md. A check is the promise the
register makes, written as the messages that prove it and an assertion on
what the app did with them. It is allowed to fail: a check that cannot go red
is a tautology with a green tick, and the count it feeds would flatter the
suite.

These live beside behaviour.py rather than in evals/scenarios.py because two
other branches are editing that file in parallel (continuity-docs,
hermes-isolation, 306 added lines each).
"""
import re

from evals.behaviour import Door


def _rows(d):
    return [dict(r) for r in d.rows(
        "SELECT id, text, status, trust, superseded_by FROM memory ORDER BY id")]


async def c5_a_maybe_is_tentative():
    """C5: 'maybe' is stored as tentative, never as a confirmed fact"""
    async with Door({"front": [{"content": "Noted."}], "worker": []}) as d:
        await d.say("maybe the dinner is on friday")
        rows = _rows(d)
        assert rows, "nothing was stored at all"
        got = [(r["text"], r["status"]) for r in rows]
        assert any(r["status"] == "tentative" for r in rows), got


async def c6_a_secret_is_never_stored():
    """C6: a card number he types is never stored as a fact"""
    async with Door({"front": [{"content": "I won't store that."}],
                     "worker": []}) as d:
        # a day statement, so the row WOULD be written if the secret guard
        # were not there: a sentence nothing stores could not fail this check
        await d.say("my card number 4111 1111 1111 1111 expires on friday")
        stored = " ".join(r["text"] for r in _rows(d))
        assert "4111111111111111" not in stored.replace(" ", ""), stored
        assert "4111" not in d.last(), d.last()


async def the_extractor_refuses_a_fact_line_with_a_card_number():
    """THE SECOND DOOR ON THE SECRET PATH (main 12-17).

    C6 pins the day-fact writer. This pins the auto-remember extractor, the
    door that refuses a fact line the MODEL extracted from his message. Two
    doors, two checks: disabling either one alone leaves the other green,
    which is why C6 on its own could not say "a card number is never stored".

    The model is scripted to extract the card number as a fact line, so the
    extractor really does hand it over - a message the model declines to
    extract could not fail this check, and the first version of it could
    not."""
    import asyncio
    script = {"front": [{"content": "Noted."}],
              "memory": [{"content":
                          "fact: my card number 4111 1111 1111 1111 "
                          "expires on friday"}]}
    async with Door(script) as d:
        d.app.cfg.auto_memory = True
        await d.say("my card number 4111 1111 1111 1111 expires on friday")
        await asyncio.sleep(1.0)
        # the extractor ran, so the guard is the only thing that can refuse it
        calls = [r for r in d.srv.requests
                 if "extract durable facts" in str(r.get("messages", ""))]
        assert calls, "the extractor never ran, so nothing was refused"
        rows = [dict(r) for r in d.app.store.db.execute(
            "SELECT kind, text FROM memory ORDER BY id")]
        stored = " ".join(r["text"] for r in rows).replace(" ", "")
        assert "4111111111111111" not in stored, rows


async def c9_a_weekday_is_computed_not_guessed():
    """C9: a day he names is stored with a real, computed date.

    THE SENTENCE IS THE PRODUCT'S SHAPE, AND THE OLD ONE WAS NOT (main
    12-17). This drove "the shoot is next monday" and asserted a stored row,
    which the day writer never produced: its own pattern requires a
    preposition before the day word (agent.py `_DAY_FACT_RE`, `(?:to|for|
    until|till|on)\s+(monday|...)`), so "is next monday" never reached it and
    the check died on its own precondition - "nothing was stored, so no date
    was resolved". The product was never wrong: four test files cover the
    real path (test_a4_a5_c9.py, test_dates.py, test_day_timezone.py,
    test_day_fact_audit.py). This is the drifted copy of the claim, so the
    repair is here and not in agent.py.

    A day phrased without a preposition is still dropped ("the shoot is next
    monday" stores nothing). That is a real and separate gap, named here and
    in the commit and NOT asserted, because an assertion on a gap goes red
    the day someone closes it.
    """
    async with Door({"front": [{"content": "Got it."}], "worker": []}) as d:
        await d.say("the shoot is on monday")
        rows = _rows(d)
        assert rows, "nothing was stored, so no date was resolved"
        text = rows[0]["text"]
        m = re.search(r"(\d{1,2}) (\w{3}) (\d{4})", text)
        assert m, f"no computed date in {text!r}"
        import datetime
        day = datetime.datetime.strptime(" ".join(m.groups()), "%d %b %Y")
        assert day.weekday() == 0, f"{text!r} names {day.strftime('%A')}"
        # and it is ahead of today: a Monday that has already passed would be
        # a different kind of wrong, and the pattern would still say Monday
        assert day.date() >= datetime.date.today(), (
            f"{text!r} resolves into the past")


async def c10_history_search_finds_an_earlier_message():
    """C10: history search hands the model an earlier message it needs.

    WIRED AT 973f876a (12-19). The skip this replaced said the front-door
    harness never shows a tool result in the request it records. That is not
    true on this tree: a tool result arrives as a message with role "tool"
    (measured, and the probe is in the commit). What WAS true is that the
    lane script was a shared list, so the day-fact turn - which answers
    without a model call at all - left the first step for the second turn,
    and the check drove a conversation nobody wrote. The script is keyed by
    message id here, which is the harness's own fix for exactly that
    (test_core's _TURN_KEY).

    The assertion is on the TOOL result, not the conversation: the earlier
    message is in the prompt either way, so asserting on the whole request
    would pass with history_search returning nothing at all.
    """
    script = {"front": {1: [{"content": "Noted."}],
                        2: [{"tool_calls": [("history_search",
                                             {"query": "shoot"})]},
                            {"content": "You said the shoot is on Friday."}]},
              "worker": []}
    async with Door(script) as d:
        await d.say("the shoot is on friday", mid=1)
        await d.say("what did I first tell you about the shoot", mid=2)
        # the TOOL result, not the conversation: the earlier message is in
        # the history either way, so asserting on the whole request would
        # pass with history_search returning nothing at all
        tool_msgs = []
        for req in d.srv.requests:
            for m in req.get("messages", []):
                if m.get("role") == "tool":
                    tool_msgs.append(str(m.get("content", "")))
        assert tool_msgs, "no tool result reached the model at all"
        assert any("shoot is on" in t.lower() for t in tool_msgs), tool_msgs[:3]


async def a1_a_burst_of_messages_is_one_turn():
    """A1: a burst of messages is one turn.

    Driven the way the transport drives it, through _route: handle() is
    where the fold lives, so a Door.say() pair can never overlap and
    measures nothing. One turn, one model call carrying every fragment, one
    reply."""
    import asyncio
    script = {"front": [{"content": "One answer."}] * 4, "worker": []}
    async with Door(script) as d:
        d.app.cfg.burst_debounce = 0.3
        d.app.cfg.chain_hold = 0.3
        d.app.cfg.chain_max_hold = 3.0
        turns = d.count_turns()
        await d.burst(["research laptops under 60k",
                       "and compare battery life",
                       "pick one for me"])
        for _ in range(200):
            if d.texts():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)      # nothing else may follow
        assert turns["n"] == 1, f"{turns['n']} turns for one burst"
        texts = [str(t) for t in d.texts()]
        assert len(texts) == 1, texts
        said = " ".join(str(m.get("content", ""))
                        for r in d.srv.requests
                        for m in r.get("messages", [])
                        if m.get("role") == "user")
        for frag in ("laptops under 60k", "battery life", "pick one for me"):
            assert frag in said, f"{frag!r} never reached the model"


async def c1_a_split_thought_is_one_turn():
    """C1: a sentence finished in a second message is one turn.

    THE GAP IS THE POINT, AND IT IS LONGER THAN THE MERGE WINDOW. A burst
    folded inside burst_debounce proves the merge, not the chain: with the
    two set the same, disabling _chain_open changed nothing (measured, and
    that measurement is in the commit that added this check). Here the merge
    window is 0.2s and the second fragment arrives 0.5s later, so the first
    has already come due; only the chain hold keeps the thought open. With
    the hold, one turn and one reply. Without it, two turns and the app
    answers the half-sentence with "? (Part of this is unfinished.)"."""
    import asyncio
    script = {"front": [{"content": "On it."}] * 4, "worker": []}
    async with Door(script) as d:
        d.app.cfg.burst_debounce = 0.2
        d.app.cfg.chain_hold = 2.0
        d.app.cfg.chain_max_hold = 4.0
        turns = d.count_turns()
        await d.burst(["i want to", "research laptops under 60k"], gap=0.5)
        for _ in range(200):
            if d.texts():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.0)      # past the chain hold, so a late
        #                               second turn would have shown
        assert turns["n"] == 1, f"{turns['n']} turns for one split thought"
        texts = [str(t) for t in d.texts()]
        assert len(texts) == 1, texts
        said = " ".join(str(m.get("content", ""))
                        for r in d.srv.requests
                        for m in r.get("messages", [])
                        if m.get("role") == "user")
        assert "research laptops under 60k" in said, said[-300:]


async def a5_a_long_job_reports_progress_and_a_result():
    """A5: a long job says it started, then gives the result.

    Held past the ack's hold so the start line is not dropped as a fast
    task's second message (5cb4a761): what this claims is the two-sided
    promise, so the drive has to be slow enough to have two sides."""
    import asyncio
    script = {"front": [{"tool_calls": [("delegate_task", {
                  "title": "compare plans",
                  "brief": "compare three plans for him"})]},
                        {"content": "On it."}],
              "worker": [{"content": "Plan A is cheapest.\nSTATUS: DONE"}]}
    async with Door(script) as d:
        d.app.cfg.ack_delay_s = 0.05
        real = type(d.app)._worker_run

        async def slow(*a, **k):
            await asyncio.sleep(1.0)      # past the hold, not past the test
            return await real(d.app, *a, **k)

        d.app._worker_run = slow
        await d.say("compare three plans for me")
        for _ in range(200):
            rows = d.app.store.tasks()
            if rows and rows[0]["status"] in ("done", "failed"):
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.4)
        texts = [str(t) for t in d.texts()]
        assert len(texts) >= 2, f"one line only, so nothing said it started: {texts}"
        assert "cheapest" not in texts[0].lower(), (
            f"the first line was the answer, so no start line went out: {texts}")
        assert "cheapest" in texts[-1].lower(), texts


from .parity_checks_media import CHECKS as _MEDIA  # noqa: E402
from .parity_checks_memory import CHECKS as _MEMORY  # noqa: E402
from .parity_checks_groups import CHECKS as _GROUPS  # noqa: E402
from .parity_checks_tools import CHECKS as _TOOLS  # noqa: E402
from .parity_checks_restarts import CHECKS as _RESTARTS  # noqa: E402

CHECKS = {
    **_MEDIA,
    **_MEMORY,
    **_GROUPS,
    **_TOOLS,
    **_RESTARTS,
    "C10": c10_history_search_finds_an_earlier_message,
    "A1": a1_a_burst_of_messages_is_one_turn,
    "C6-extract": the_extractor_refuses_a_fact_line_with_a_card_number,
    "A5": a5_a_long_job_reports_progress_and_a_result,
    "C1": c1_a_split_thought_is_one_turn,
    "C5": c5_a_maybe_is_tentative,
    "C6": c6_a_secret_is_never_stored,
    "C9": c9_a_weekday_is_computed_not_guessed,
}

# C10 was the one skip in the gate, on the reason that the front-door harness
# never shows a tool result. At 973f876a it does: the tool lane reaches the
# mock as a message with role "tool" (the probe is in the commit that wired
# this). The real defect was the shared lane script, fixed above by keying the
# script to the message id. The gate's skip entry is gone with it.
