"""A cancel names what it cancels (main 12-17).

From his side: "cancel my reminder at 12:30 every day" with one reminder live
at 6:28 AM cancelled that reminder. The lane's one-candidate fallback treats
any cancel as naming the only thing there is, and a time he named is not the
same as no name at all. Cancelling the wrong reminder is worse than asking.

Four shapes, because the fix for the first must not make the last one say
something confident and wrong in the other direction.
"""
import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

ASK = "cancel my reminder at 12:30 every day"


def _drive(tmp_path, reminders, ask=ASK):
    def step(body):
        return {"content": "MODEL-ANSWER"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"
    now = time.time()
    for minutes, text in reminders:
        app.store.reminder_add(now + minutes * 60, text)
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        # A CANCEL IS SHOWN BEFORE IT HAPPENS (no-commands, part C): the turn
        # parks on a card, so the drive answers it the way he would and then
        # lets the turn finish. A test that only awaited handle() would sit
        # on the card until the harness timed out.
        task = asyncio.create_task(app.handle({"text": ask,
                                               "message_id": 1}))
        for _ in range(100):
            await asyncio.sleep(0.02)
            live = [k for k, p in app.pending_approvals.items()
                    if not p.get("answered")]
            if live:
                tid = max(live)
                await app._callback({"data": f"ap:{tid}",
                                     "callback_id": "cb",
                                     "message_id": 91})
                break
        await asyncio.wait_for(task, 60)
        for _ in range(40):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    left = [dict(r) for r in app.store.db.execute(
        "SELECT text, due FROM reminders").fetchall()]
    said = [b for k, b in app.tg.sent if k == "text"]
    return app, srv, events, left, said


def _named_at(app, minutes):
    """The clock time a reminder this many minutes out is set for, in his
    zone - the string a cancel has to match.

    HIS ZONE, NOT THE BOX'S (12-19): this said "in his zone" and read
    time.localtime, so on a UTC box the ask named 08:27 for a reminder he
    reads as 13:57 and the product rightly refused it. _drive sets
    cfg.timezone to Asia/Calcutta; this reads the same zone."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(time.time() + minutes * 60,
                                  ZoneInfo("Asia/Calcutta")).strftime("%H:%M")


def test_a_cancel_that_names_another_time_cancels_nothing(tmp_path):
    app, srv, events, left, said = _drive(tmp_path, [(90, "call the bank")])
    assert left, ("the only reminder was cancelled by a cancel that named a "
                  "different time: " + str(said[-1:]))
    assert "Nothing is set for 12:30" in said[-1], said
    assert [e for e, _f in events if e == "reminder_cancel_time_mismatch"]


@pytest.fixture
def _box_in_utc(monkeypatch):
    """The box in a zone that is NOT his, so a cancel matched against the
    box's clock reds on any box, not only on a UTC one. monkeypatch puts TZ
    back; tzset() tells the C library."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_cancel_naming_the_reminders_own_time_cancels_it(tmp_path,
                                                          _box_in_utc):
    minutes = 60
    hm = _named_at(None, minutes)
    app, srv, events, left, said = _drive(
        tmp_path, [(minutes, "check the box")],
        ask=f"cancel my reminder at {hm}")
    assert not left, ("the cancel named the time it is set for and it was "
                      "not cancelled: " + str(said[-1:]))
    assert "Cancelled" in said[-1], said


def test_one_of_two_without_a_time_still_asks(tmp_path):
    app, srv, events, left, said = _drive(
        tmp_path, [(60, "check the box"), (120, "call the bank")],
        ask="cancel the reminder")
    assert len(left) == 2, left
    assert "Which one?" in said[-1], said


def test_nothing_set_says_so_and_cancels_nothing(tmp_path):
    app, srv, events, left, said = _drive(tmp_path, [])
    assert not left
    assert "Nothing is set" in said[-1] or "nothing is set" in said[-1], said


def test_a_cancel_ask_never_sets_a_reminder(tmp_path):
    """The gate is a REQUEST test, and a cancel is the opposite request. It
    names a reminder and a resolved cadence - "cancel my reminder at 12:30
    every day" - so a gate that only asks "does this name a reminder with a
    time" would SET one. The cancel lane answers first today, which is exactly
    why this waited for the day that lane misses."""
    from solus.agent import _is_a_reminder_request
    for ask in ("cancel my reminder at 12:30 every day",
                "delete the reminder at 12:30 every day",
                "stop reminding me at 12:30 every day",
                "remove my reminder at 12:30 every day"):
        assert not _is_a_reminder_request(ask), ask
    assert _is_a_reminder_request("remind me to check the box at 12:30 "
                                  "every day")
