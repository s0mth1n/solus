"""A reminder he asks for in Hinglish is a reminder (12-19).

He writes English and Hinglish. "kal subah 7 baje yaad dilana gym jaana hai"
is "remind me tomorrow at 7am, I have to go to the gym" - and on main the
model's set_reminder call for it was refused with "his message asks for no
reminder - do not set one", because every cue check knew only the English
words. The parser already read "kal subah 7 baje" as 07:00 tomorrow; the gate
in front of it threw the ask away, so he got nothing and was told nothing.

The ask is "yaad dila..." (make me remember) or "yaad karwa..." in either
script. "mujhe yaad hai" (I remember) and "yaad dilaya tha" (you reminded me)
are not asks, and stay refused.
"""
import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone

import pytest

from solus import agent as ag
from solus import tools
from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 8, 0, tzinfo=IST)     # Monday morning, his zone

_needs_translit = pytest.mark.skipif(
    importlib.util.find_spec("indic_transliteration") is None,
    reason="needs indic-transliteration (requirements.txt) for Devanagari")


def _drive(tmp_path, ask, calls):
    script = {"front": [{"tool_calls": calls}]
              + [{"content": "ok"} for _ in range(6)], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: NOW if ts is None else \
        datetime.fromtimestamp(ts, IST)
    try:
        asyncio.run(asyncio.wait_for(
            app.handle({"text": ask, "message_id": 1}), timeout=60))
        rows = [(datetime.fromtimestamp(r["due"], IST), r["text"])
                for r in app.store.reminders_upcoming(5)]
        return rows, app.store.schedules_all()
    finally:
        srv.stop()


@pytest.mark.parametrize("ask,when,obj,day,hour", [
    ("kal subah 7 baje yaad dilana gym jaana hai",
     "kal subah 7 baje", "gym jaana hai", 22, 7),
    ("parso shaam 6 baje mujhe yaad dila dena doctor ko call karna",
     "parso shaam 6 baje", "doctor ko call karna", 23, 18),
    # late at night is the case a quiet-hours schedule would have held to
    # the morning: a reminder he set fires when he said
    ("aaj raat 11 baje yaad dilao dawai leni hai",
     "aaj raat 11 baje", "dawai leni hai", 21, 23),
])
def test_a_hinglish_ask_sets_one_reminder_at_his_time(tmp_path, ask, when,
                                                      obj, day, hour):
    rows, scheds = _drive(tmp_path, ask, [
        ("set_reminder", {"text": obj, "when": when})])
    assert len(rows) == 1, (rows, [dict(s) for s in scheds])
    due, text = rows[0]
    assert (due.day, due.hour, due.minute) == (day, hour, 0), rows
    assert text == obj, rows
    assert scheds == [], [dict(s) for s in scheds]


def test_a_voice_note_reaches_the_turn_in_the_transliterators_spelling(tmp_path):
    """A voice note is Devanagari from the ASR and the voice turn hands the
    transliterator's Latin on (agent: DEVANAGARI IN, LATIN OUT), which drops
    the final vowels - "yaad dilana" arrives as "yad dilan". That spelling is
    the one the cue has to read."""
    rows, _ = _drive(tmp_path, "kal subah 7 baje yad dilan jim jan hai", [
        ("set_reminder", {"text": "jim jan hai", "when": "kal subah 7 baje"})])
    assert len(rows) == 1, rows
    assert (rows[0][0].day, rows[0][0].hour) == (22, 7), rows


@_needs_translit
def test_typed_devanagari_is_read_as_the_same_words():
    t = "कल सुबह 7 बजे याद दिलाना जिम जाना है"
    assert tools._reminder_asked(t) and ag._is_a_reminder_request(t)
    assert not ag._is_a_reminder_request("मुझे याद है")


@pytest.mark.parametrize("text", [
    "kal subah 7 baje yaad dilana gym jaana hai",
    "mujhe yaad dila dena",
    "yaad dilao",
    "yaad karwa dena kal",
    "do baje yaad dila dena",
])
def test_the_cue_checks_read_the_hinglish_ask(text):
    assert tools._reminder_asked(text), text
    assert ag._is_a_reminder_request(text), text


@pytest.mark.parametrize("text", [
    "mujhe yaad hai kal meeting hai",        # I remember
    "tumne yaad dilaya tha",                 # you reminded me
    "kya tumhe yaad hai?",                   # a question
])
def test_remembering_is_not_an_ask(text):
    assert not ag._is_a_reminder_request(text), text


def test_remembering_does_not_set_a_reminder(tmp_path):
    rows, scheds = _drive(tmp_path, "mujhe yaad hai kal subah 7 baje meeting hai",
                          [("set_reminder", {"text": "meeting hai",
                                             "when": "kal subah 7 baje"})])
    assert rows == [] and scheds == [], rows
