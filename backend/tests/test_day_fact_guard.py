"""An instruction or an ask that names a day is not a fact.

Two live cases stored malformed sentences: an instruction ("email my
landlord that I'll pay the rent on friday") and a request ("can you email
the landlord on friday"). Neither is a day fact. A stated fact with a
prepositional subject ("no, my flight is to Delhi on friday") is a fact and
is built properly rather than dropped; when the composer cannot build a
proper sentence at all it stores nothing rather than a broken one. A
reminder with a weekday still works.
"""
import asyncio
import re
from datetime import date

from test_core import make_app, run
from solus.agent import _next_weekday_on

BAD = [
    "email my landlord that I'll pay the rent on friday",
    "can you email the landlord on friday",
    "message the landlord that the rent is due on friday",
    # answered by the flight-search route, which asks for a city and
    # stores nothing: kept here as a no-store case
    "the flight to delhi is on friday",
    # A NEGATION OR A HEDGE IS NOT A FACT (12-16): these were stored as
    # "the Sam isn't coming is on Friday 18 Dec 2026" and "the not sure the
    # shoot is on Friday", so the row that came back later said the opposite
    # of what he said.
    "the Sam isn't coming on friday",
    "the shoot isn't on friday",
    "the shoot is not going ahead on friday",
    "not sure the shoot is on friday",
    "the shoot isn't until friday",
]
# FIRST PERSON IS UNAMBIGUOUS, so his own sentence is kept with the day
# resolved - and never re-composed into "the I'm flying to Delhi is on
# Friday". These were the six sentences a verification pass broke the guard
# with (12-16).
FIRST_PERSON = [
    ("I'm flying to Delhi on friday", "flying to Delhi"),
    ("I've got the shoot on friday", "shoot"),
    ("we're meeting the landlord on friday", "landlord"),
]
GOOD = [
    ("the plumber is coming on friday", "plumber"),
    ("the dentist appointment is on monday", "dentist"),
    ("the shoot is on tuesday", "shoot"),
    ("the meeting with the landlord is on friday", "landlord"),
    # a stated fact with a prepositional subject is repaired, not dropped
    ("my flight is to Delhi on friday", "Delhi"),
    ("no, my flight is to Delhi on friday", "Delhi"),
]


def _app(tmp_path, front):
    return make_app(tmp_path, {"front": front,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, text, mid):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": 555})
        await asyncio.sleep(0.2)

    run(go())


def _facts(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT text FROM memory ORDER BY id")]


def test_an_instruction_or_ask_naming_a_day_stores_nothing(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    for i, text in enumerate(BAD, 1):
        _send(app, text, i)
    srv.stop()
    texts = [b for k, b in app.tg.sent if k == "text"]
    for t in texts:
        assert "is on" not in t.lower(), texts      # no malformed sentence
        assert not t.lower().startswith("noted"), texts
    assert _facts(app) == [], _facts(app)


def test_a_real_fact_with_a_day_is_stored_well_formed(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    for i, (text, word) in enumerate(GOOD, 1):
        _send(app, text, i)
        facts = _facts(app)
        assert any(word in f for f in facts), (text, facts)
        mine = [f for f in facts if word in f]
        assert all(f.count(" is ") <= 1 for f in mine), mine
        day = re.search(r"on (\w+day) (\d{1,2} \w{3} \d{4})", mine[0])
        assert day, mine
    srv.stop()


def test_a_reminder_with_a_weekday_still_works(tmp_path, monkeypatch):
    # HIS FRIDAY AT 9, NOT THE BOX'S (12-19): the reminder is due 09:00 in
    # cfg.timezone, and this test read it with time.localtime and counted
    # "the coming Friday" from date.today() - both the box's clock - so it
    # passed on his IST laptop and read 03:30 on a UTC box. The process runs
    # in a zone that is NOT his and both sides are read in his zone, so a
    # product that went back to the box's clock reds on every box.
    import time as _t
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    monkeypatch.setenv("TZ", "UTC")
    _t.tzset()
    try:
        app, srv = _app(tmp_path, [{"tool_calls": [
            ("set_reminder", {"text": "call the plumber",
                              "when": "friday at 9am"})]},
            {"content": "Reminder set."}])
        _send(app, "remind me to call the plumber on friday at 9am", 1)
        srv.stop()
    finally:
        monkeypatch.undo()
        _t.tzset()
    rows = app.store.db.execute(
        "SELECT text, due FROM reminders").fetchall()
    assert rows, "the reminder was not set"
    text, due = rows[0][0], rows[0][1]
    assert "plumber" in text.lower(), text
    his = ZoneInfo(app.cfg.timezone)
    got = _dt.fromtimestamp(due, his).strftime("%Y-%m-%d %H:%M")
    want_day = _dt.strptime(
        str(_next_weekday_on("friday", _dt.now(his).date())),
        "%d %b %Y").date().isoformat()
    assert got == want_day + " 09:00", (got, want_day)   # the coming Friday


def test_a_copular_place_is_rebuilt_not_dropped(tmp_path, monkeypatch):
    """A stated fact this path can state properly is not lost: "my flight
    is to Delhi on friday" becomes one noun phrase instead of being
    refused (main 12-16)."""
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "my flight is to Delhi on friday", 1)
    facts = _facts(app)
    assert any("flight to Delhi" in f for f in facts), facts
    assert all(f.count(" is ") <= 1 for f in facts), facts
    _send(app, "no, my flight is to Mumbai on friday", 2)
    live = _facts(app)
    assert any("flight to Mumbai" in f for f in live), live
    assert all(" is to " not in f for f in live), live
    srv.stop()


def test_a_first_person_contraction_keeps_his_sentence(tmp_path, monkeypatch):
    """A contraction is still the pronoun: "I'm flying to Delhi on friday"
    used to be stored as "the I'm flying to Delhi is on Friday 18 Dec 2026".
    It is his own sentence with the day resolved, and he is told what was
    kept."""
    for i, (text, words) in enumerate(FIRST_PERSON, 1):
        app, srv = _app(tmp_path / f"case{i}", [{"content": "MODEL ANSWER"}] * 6)
        _send(app, text, 1)
        srv.stop()
        facts = _facts(app)
        assert len(facts) == 1, (text, facts)
        row = facts[0]
        assert "the I'm" not in row and "the I've" not in row \
            and "the we're" not in row, row
        assert not row.startswith("the I"), row
        assert " is on " not in row, row        # no invented verb
        assert words in row, (text, row)
        assert row.endswith(_next_weekday_on("friday", date.today())), row
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any(b.startswith("Noted - ") for b in said), (text, said)


def test_a_negated_subject_stores_nothing(tmp_path, monkeypatch):
    """A row that says the opposite of what he said is worse than no row.
    A plain hedge is not refused here: C5 stores it tentative, because a
    maybe recorded as a maybe is what he said."""
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    for i, text in enumerate([t for t in BAD if "n't" in t or "not" in t], 1):
        _send(app, text, i)
    srv.stop()
    assert _facts(app) == [], _facts(app)
    said = [b for k, b in app.tg.sent if k == "text"]
    assert not any(b.lower().startswith("noted") for b in said), said
    for b in said:
        assert "coming is on" not in b, said
        assert "not sure the shoot is on" not in b.lower(), said


def test_a_hedge_is_left_to_the_hedge_branch_and_a_negation_is_refused():
    """The line between the two lists: a negation says the opposite of the
    row and is never stored; a hedge is his uncertainty and belongs to C5
    (day-fact-hedge), which stores it tentative. If a hedge word creeps back
    into _SUBJECT_NO, C5's rows can never be written and this goes red."""
    from solus.agent import Solus
    for sub in ("the Sam isn't coming", "the shoot is not going ahead",
                "the shoot never happens", "the shoot isn't until"):
        assert Solus._subject_refuses(sub) is True, sub
    for sub in ("maybe the shoot", "perhaps the shoot",
                "probably the shoot", "possibly the shoot", "the shoot"):
        assert Solus._subject_refuses(sub) is False, sub
