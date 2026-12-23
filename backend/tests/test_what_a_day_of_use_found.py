"""Three defects a day of ordinary use found end to end (12-23, the day run
in evals/scenarios.py::a_day_with_stick), each pinned here on its own.

- "add buy printer ink to my todo list" fell through to the model, which had
  no tool to add a todo: "my todo list" was not one of the phrasings matched.
- A reminder set for tomorrow morning was confirmed "Reminder set for 09:00
  (in 925.245 minutes)": a float, in minutes, and no day.
- "let's go with the ThinkPad, the keyboard is better" left no decision: the
  extractor's "buy the ThinkPad" carries one word of his out of two, under
  the grounding share, so the decision was dropped as not his."""
import asyncio
import time

from stick import agent, tools
from test_core import make_app, run


def test_add_to_my_todo_list_adds_a_todo(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "SHOULD NOT"}]})
    try:
        n = len(srv.requests)
        run(app.handle({"text": "add buy printer ink to my todo list",
                        "message_id": 3}))
        texts = " ".join(str(t) for t in app.store.db.execute(
            "SELECT text FROM todos").fetchall() for t in t)
        assert "buy printer ink" in texts, texts
        assert len(srv.requests) == n, "the model was asked to add it"
    finally:
        srv.stop()


def test_the_todo_phrasings_he_uses_all_match():
    for t in ("add milk to my todo list", "add milk to my to-do list",
              "put milk on my todo list", "add milk to my to do list",
              "add milk to my todos", "add milk to my list"):
        m = agent._TODO_ADD_PLAIN.match(t)
        assert m and m.group("what") == "milk", t


def test_a_reminder_for_tomorrow_names_the_day_not_minutes():
    now = time.time()
    from stick.dates import day_in, zone
    tz = zone()
    # a due time on the next calendar day in his zone
    due = now + 86400
    assert day_in(tz, due) != day_in(tz, now)
    said = tools._reminder_wait(due, now)
    assert said in (" tomorrow", " on " + __import__("stick.dates", fromlist=["x"]).fmt_in(tz, due, "%a %d %b")), said
    assert "minute" not in said and "." not in said, said


def test_a_near_reminder_says_whole_minutes():
    now = 1_800_000_000.0
    assert tools._reminder_wait(now + 2 * 60 + 13, now) == " (in 2 minutes)"
    assert tools._reminder_wait(now + 60, now) == " (in 1 minute)"
    assert tools._reminder_wait(now + 3600, now) == " (in 60 minutes)"


def test_a_short_wait_over_midnight_keeps_its_minutes():
    """Main's CI at 22:48 his time: "remind me in an hour and a half" said
    "00:18 tomorrow" with no ninety minutes in it."""
    from stick.dates import day_in, zone
    tz = zone()
    now = 1_800_000_000.0
    while day_in(tz, now + 90 * 60) == day_in(tz, now):
        now += 600
    said = tools._reminder_wait(now + 90 * 60, now)
    assert said == " tomorrow (in 90 minutes)", said


def test_a_decision_in_other_verbs_is_still_his():
    said = "let's go with the ThinkPad, the keyboard is better"
    assert agent._decision_grounded("buy the ThinkPad", said)
    # the thing decided on still has to be his
    assert not agent._decision_grounded("buy the Dell XPS", said)
    assert not agent._decision_grounded("buy", said)


def test_the_paraphrased_decision_reaches_the_ledger(tmp_path):
    app, srv = make_app(tmp_path, {"front": ["ok"]})
    try:
        async def extract(text, **kw):
            return {"content": "decision: buy the ThinkPad | about laptop | "
                               "because the keyboard is better"}
        app._auto_remember_call = extract
        run(app._auto_remember(
            "let's go with the ThinkPad, the keyboard is better", msg_id=4))
        rows = [dict(r) for r in app.store.db.execute(
            "SELECT decision, why FROM decisions").fetchall()]
        assert rows and rows[0]["decision"] == "buy the ThinkPad", rows
        assert rows[0]["why"] == "the keyboard is better", rows
    finally:
        srv.stop()
