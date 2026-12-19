"""A time that has passed is not a time that could not be read.

"today at 5pm" said at 6pm was answered with the usage line, "could not read
the time", which is false: the phrase read perfectly and the hour is simply
gone. The refusal now carries its reason, and it does not roll to tomorrow -
that is a different day from the one he said.
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402


def _app(tmp_path, when):
    app, srv = make_app(tmp_path / "s", {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: when
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    return app, srv


def _due(app):
    """The one queued schedule's due epoch, or None when nothing queued."""
    row = app.store.db.execute(
        "SELECT next_due FROM schedules ORDER BY id DESC LIMIT 1").fetchone()
    return None if row is None else row["next_due"]


def test_today_at_5pm_at_6pm_says_it_has_passed(tmp_path):
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app.schedule_from_text("today at 5pm", "call the bank")
        assert out.startswith("error:"), out
        assert "5pm" in out, out
        assert "has passed" in out, out
        assert "tomorrow" in out, out
        # the false part: he did say something intelligible
        assert "could not read the time" not in out, out
        assert _due(app) is None, "a passed time must not queue"
    finally:
        srv.stop()


def test_tonight_keeps_the_word_he_used(tmp_path):
    now = datetime(2026, 12, 16, 22, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app.schedule_from_text("tonight at 9pm", "water the plants")
        assert "9pm tonight has passed" in out, out
    finally:
        srv.stop()


def test_a_today_that_is_still_ahead_still_schedules(tmp_path):
    now = datetime(2026, 12, 16, 9, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app.schedule_from_text("today at 5pm", "call the bank")
        assert out.startswith("scheduled"), out
        assert _due(app) == now.replace(hour=17, minute=0, second=0,
                                        microsecond=0).timestamp()
    finally:
        srv.stop()


def test_an_unreadable_phrase_still_gets_the_usage_line(tmp_path):
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app.schedule_from_text("blursday", "call the bank")
        assert "could not read the time" in out, out
    finally:
        srv.stop()


def test_tomorrow_is_untouched_by_the_past_check(tmp_path):
    now = datetime(2026, 12, 16, 23, 30, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app.schedule_from_text("tomorrow at 5pm", "call the bank")
        assert out.startswith("scheduled"), out
        assert _due(app) == (now + timedelta(days=1)).replace(
            hour=17, minute=0, second=0, microsecond=0).timestamp()
    finally:
        srv.stop()


def _tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo("Asia/Kolkata")


# --- every door, not just the chat one -------------------------------------
# _parse_when has four callers. Raising from one of them and catching it in
# only the chat path left the app's cron_create JSON door throwing where it
# used to refuse (a 500 for the app) and two helpers with no handler at all.
# Each door maps the reason to its own shape, and the count below is the
# guard: a fifth door fails the test until it is handled too.

def test_cron_create_door_refuses_instead_of_raising(tmp_path):
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app._cron_control("cron_create:" + json.dumps(
            {"when": "today at 5pm", "text": "check the report folder"}))
        assert out["ok"] is False, out
        assert "has passed" in out["error"], out
        assert _due(app) is None
    finally:
        srv.stop()


def test_cron_create_door_still_refuses_an_unreadable_when(tmp_path):
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app._cron_control("cron_create:" + json.dumps(
            {"when": "blursday", "text": "check the report folder"}))
        assert out["ok"] is False and "can't parse when" in out["error"], out
    finally:
        srv.stop()


def test_the_reminder_backstop_swallows_a_passed_time(tmp_path):
    import asyncio
    from unittest import mock
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        with mock.patch("solus.agent._when_from_turn",
                        return_value="today at 5pm"), \
             mock.patch("solus.tools._reminder_asked",
                        return_value=True):
            asyncio.run(app._reminder_backstop("remind me to call at 5pm"))
        assert not getattr(app, "_reminder_acked", False)
        assert _due(app) is None
    finally:
        srv.stop()


def test_the_reschedule_target_helper_returns_none(tmp_path):
    """_move_due read the wall clock, so "today at 5pm" was a passed target
    only after 5pm - the test aged with the clock. It takes the caller's
    clock now, so the answer is the same at every real hour."""
    from solus.agent import _move_due
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    assert _move_due("today at 5pm", now.timestamp(), "Asia/Kolkata",
                     now=now.timestamp()) is None
    # and the same phrase is a future target earlier in the day, which is
    # what makes this a clock test rather than a fixed answer
    morning = datetime(2026, 12, 16, 9, 0, tzinfo=_tz())
    assert _move_due("today at 5pm", morning.timestamp(), "Asia/Kolkata",
                     now=morning.timestamp()) is not None


def _parse_when_calls(source):
    """(every call site line, the ones outside a _WhenError try).

    Both shapes count: a bare `_parse_when(...)` and an attribute call on
    any receiver, `self._parse_when(...)` / `agent._parse_when(...)`. A
    guard that only sees one shape cannot fail on the other, which is the
    same defect as a check that cannot fail."""
    import ast
    tree = ast.parse(source)

    def is_call(n):
        if not isinstance(n, ast.Call):
            return False
        f = n.func
        return ((isinstance(f, ast.Name) and f.id == "_parse_when")
                or (isinstance(f, ast.Attribute) and f.attr == "_parse_when"))

    calls = [n.lineno for n in ast.walk(tree) if is_call(n)]
    handled = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        names = set()
        for h in node.handlers:
            t = h.type
            if isinstance(t, ast.Name):
                names.add(t.id)
            elif isinstance(t, ast.Tuple):
                names.update(e.id for e in t.elts
                             if isinstance(e, ast.Name))
        if "_WhenError" not in names:
            continue
        for stmt in node.body:
            for sub in ast.walk(stmt):
                if is_call(sub):
                    handled.add(sub.lineno)
    return calls, [ln for ln in calls if ln not in handled]


def test_every_caller_of_parse_when_handles_the_reason():
    """The door counter, over both call shapes."""
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1]
           / "solus" / "agent.py").read_text(encoding="utf-8")
    calls, missed = _parse_when_calls(src)
    assert len(calls) >= 4, (
        f"only {len(calls)} call sites found - did the parse move?")
    assert not missed, (
        f"_parse_when can raise _WhenError and these call sites do not "
        f"catch it: lines {missed}. Each door maps it to its own refusal "
        f"shape (a dict for the app's cron door, None for a helper, an "
        f"'error: <reason>' string for the chat path).")


def test_the_counter_sees_an_attribute_call():
    """The proof that the guard is not blind to `self._parse_when(...)`."""
    src = (
        "def door(self):\n"
        "    return self._parse_when(w, self.cfg.timezone)\n"
        "\n"
        "def ok_door(self):\n"
        "    try:\n"
        "        return self._parse_when(w, tz)\n"
        "    except _WhenError as e:\n"
        "        return str(e)\n")
    calls, missed = _parse_when_calls(src)
    assert calls == [2, 6], calls
    assert missed == [2], missed


def test_the_counter_sees_a_call_through_another_name():
    src = (
        "def door(app):\n"
        "    return app._parse_when(w, tz)\n")
    calls, missed = _parse_when_calls(src)
    assert missed == [2], (calls, missed)


# --- the other three phrase-time sites with the same defect -----------------

def test_today_morning_at_6pm_never_schedules_a_past_due(tmp_path):
    """This rule had no past check at all: "today morning" said at 6pm
    scheduled 09:00, a fire time nine hours gone, and the reply named it
    as if it were ahead."""
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        for phrase, part in (("today morning", "morning"),
                             ("today afternoon", "afternoon")):
            out = app.schedule_from_text(phrase, "call suresh")
            assert out.startswith("error:"), (phrase, out)
            assert "has passed" in out and part in out, (phrase, out)
            assert "tomorrow" in out, (phrase, out)
            assert _due(app) is None, f"{phrase} queued a past fire time"
    finally:
        srv.stop()


def test_a_bare_hour_that_has_passed_is_the_next_one(tmp_path):
    """"at 4" at 6pm returned None, so he was told he was unreadable.

    RULING CHANGED 12-19 (main). This used to ask ("4pm today has passed -
    did you mean tomorrow?"). The ask was right in shape and wrong in
    practice: the guard that asks "did he name a time?" reads a raise as no
    clock, so "remind me at 5 to call the plumber and note that the boiler is
    making a noise" was answered "his message gives no time" and nothing was
    set - the most natural reminder shape in the language, refused. A bare
    hour is the next one now, and the reply names the one it took.
    """
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        out = app.schedule_from_text("at 4", "call suresh")
        assert "could not read the time" not in out, out
        assert out.startswith("scheduled"), out
        due = _due(app)
        assert due is not None, out
        assert "4pm" in out or "16:00" in out, out
        # the next 4 o'clock from 18:00 is tomorrow at 16:00
        assert datetime.fromtimestamp(due, _tz()).strftime("%Y-%m-%d") \
            == "2026-12-17", due
        # and a bare hour still ahead is untouched
        assert app.schedule_from_text("at 11", "call suresh").startswith(
            "scheduled")
    finally:
        srv.stop()


def test_a_bare_day_word_asks_for_the_time(tmp_path):
    """A clear day with no clock is a question, the same answer the bare
    weekday already gave - not the usage line."""
    now = datetime(2026, 12, 16, 18, 0, tzinfo=_tz())
    app, srv = _app(tmp_path, now)
    try:
        for phrase in ("tonight", "today", "tomorrow", "friday"):
            out = app.schedule_from_text(phrase, "call suresh")
            assert out.startswith("error:"), (phrase, out)
            assert "no time given" in out, (phrase, out)
            assert "could not read the time" not in out, (phrase, out)
    finally:
        srv.stop()
