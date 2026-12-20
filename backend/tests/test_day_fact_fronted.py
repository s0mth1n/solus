"""A day in front is the same statement.

"friday I'm at the dentist" names a day and a thing, and the composer used
to drop it without a word: nothing stored, no note, and the model answered
as if he had said nothing about a date (12-16). It is re-ordered into the
shape the composer reads and composed by the same code, so it lands as
"I'm at the dentist on Friday 18 Dec 2026". A fronted day on an ask or an
instruction is still not a fact.
"""
import asyncio
import re
from datetime import date

from test_core import make_app, run
from solus.agent import _next_weekday_on

FRONTED = [
    ("friday I'm at the dentist", "dentist", "friday"),
    ("monday the board meeting", "board meeting", "monday"),
    ("saturday the plumber is coming", "plumber", "saturday"),
]
NOT_A_FACT = [
    "friday can you email the landlord",
    "friday please email sam about the shoot",
    "monday can we move the shoot",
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


def test_a_fronted_day_is_stored_and_he_is_told(tmp_path, monkeypatch):
    for i, (text, words, day) in enumerate(FRONTED, 1):
        app, srv = _app(tmp_path / f"case{i}", [{"content": "MODEL ANSWER"}] * 6)
        _send(app, text, 1)
        srv.stop()
        facts = _facts(app)
        assert len(facts) == 1, (text, facts)
        row = facts[0]
        assert words in row, (text, row)
        from datetime import datetime
        from zoneinfo import ZoneInfo
        _his_today = datetime.now(ZoneInfo(app.cfg.timezone)).date()
        assert row.endswith(_next_weekday_on(day, _his_today)), (text, row)
        assert re.search(r"on [A-Z][a-z]+day \d{1,2} \w{3} \d{4}$", row), row
        assert row.count(" is ") <= 1, row
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any(b.startswith("Noted - ") for b in said), (text, said)


def test_a_fronted_day_on_an_ask_or_an_instruction_stores_nothing(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    for i, text in enumerate(NOT_A_FACT, 1):
        _send(app, text, i)
    srv.stop()
    assert _facts(app) == [], _facts(app)
    said = [b for k, b in app.tg.sent if k == "text"]
    assert not any(b.lower().startswith("noted") for b in said), said


def test_a_hedge_in_front_of_a_fronted_day_keeps_the_hedge(tmp_path, monkeypatch):
    """The combination: a hedge, then the day in front. It was dropped in
    silence - no row and no note - because the fronted-day reader did not see
    past the hedge. It is his sentence with the day resolved and his
    uncertainty kept."""
    for i, (text, day) in enumerate([("maybe friday I'm at the dentist",
                                      "friday"),
                                     ("perhaps friday I'm at the dentist",
                                      "friday")], 1):
        app, srv = _app(tmp_path / f"h{i}", [{"content": "MODEL ANSWER"}] * 6)
        _send(app, text, 1)
        srv.stop()
        rows = [(r[0], r[1]) for r in app.store.db.execute(
            "SELECT text, status FROM memory ORDER BY id")]
        assert len(rows) == 1, (text, rows)
        row, status = rows[0]
        assert "dentist" in row, (text, row)
        from datetime import datetime
        from zoneinfo import ZoneInfo
        _his_today = datetime.now(ZoneInfo(app.cfg.timezone)).date()
        assert row.endswith(_next_weekday_on(day, _his_today)), (text, row)
        assert status == "tentative", (text, status)
