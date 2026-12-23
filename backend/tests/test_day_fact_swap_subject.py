"""The swap door retires the row the subject names, or none at all.

Measured 12-16: "the shoot is on friday" then "i meant sunday not friday for
the party" retired the SHOOT row and said "Changed it - the shoot is on Sunday
20 Dec 2026." The door read the subject "party" and then matched any live row
holding the old day, so it changed a fact he did not name and announced the
change as if it were the party's. A correction that lands on the wrong fact
and says so confidently is worse than the silence it replaced.
"""
import asyncio

from stick.agent import _next_weekday_on
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 12,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, texts):
    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.3)
    run(go())
    live = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]
    said = [b for k, b in app.tg.sent if k == "text"]
    return live, said


def test_a_subject_that_names_another_thing_does_not_touch_the_stored_row(
        tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["the shoot is on friday",
                             "i meant sunday not friday for the party"])
    friday = _next_weekday_on("friday", app._local_now().date())
    srv.stop()
    # the shoot is untouched, date and all
    assert "the shoot is on Friday " + friday in live, live
    # and the reply does not claim it changed the shoot
    assert "the shoot" not in said[-1].lower(), said[-1]


def test_the_named_subject_is_the_row_that_moves(tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["the shoot is on friday",
                             "the dinner is on friday",
                             "i meant sunday not friday for the shoot"])
    friday = _next_weekday_on("friday", app._local_now().date())
    sunday = _next_weekday_on("sunday", app._local_now().date())
    srv.stop()
    assert "the dinner is on Friday " + friday in live, live
    assert "the shoot is on Sunday " + sunday in live, live
    assert "the dinner" not in said[-1].lower(), said[-1]


def test_an_ambiguous_subject_asks_instead_of_picking_one(tmp_path):
    app, srv = _app(tmp_path)
    live, said = _send(app, ["the shoot with sam is on friday",
                             "the shoot with priya is on friday",
                             "i meant sunday not friday for the shoot"])
    friday = _next_weekday_on("friday", app._local_now().date())
    srv.stop()
    # nothing moved: both rows are still on the Friday
    assert len(live) == 2 and all(friday in r for r in live), live
    # and the question reads like a person asking, not a report about rows:
    # the day once, the two rows told apart by the words that differ, no
    # second copy of the date they share
    line = said[-1]
    assert line.startswith("Two on Friday:"), line
    assert "priya" in line.lower() and "sam" in line.lower(), line
    assert " or " in line and "?" in line, line
    assert line.endswith("Nothing's changed yet."), line
    assert friday not in line, line


def test_the_count_is_every_row_not_the_ones_that_fit(tmp_path):
    """Five live rows on the Friday, three named. The sentence said "Three on
    Friday" while the trace for the same turn recorded of=5 - a number wrong
    in the direction that matters: he is told three things need choosing
    between when five do, and two are neither named nor counted (gate 5,
    12-16)."""
    app, srv = _app(tmp_path)
    live, said = _send(app, ["the shoot with jo is on friday",
                             "the shoot with ana is on friday",
                             "the shoot with dev is on friday",
                             "the shoot with kim is on friday",
                             "the shoot with lee is on friday",
                             "i meant sunday not friday for the shoot"])
    srv.stop()
    assert len(live) == 5, live
    line = said[-1]
    assert line.startswith("Five on Friday:"), line
    assert "and 2 more" in line, line
