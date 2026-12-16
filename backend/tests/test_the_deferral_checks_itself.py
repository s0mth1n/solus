"""A rule that hands its work to a later step has to check the step ran.

The reminder-claim guard steps back for the backstop: the model's sentence is
returned unjudged because the backstop runs after the guards and is expected to
write the row the sentence describes. The assumption was never checked. When
the backstop set nothing - his words carried no time to place - nothing
corrected the sentence and a false claim about his reminders went out as fact
(main 12-17, driven on real turns: "what did I say about the reminder?" and
"remind me at 6 to check the box" both delivered "I've set a reminder for 6pm."
with no row behind it).

The invariant: no line claiming a reminder change reaches him unless a row was
written for it, checked AFTER the fact rather than assumed before.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_core import make_app, run  # noqa: E402

CLAIM = "I've set a reminder for 6pm."


def _app(tmp_path, steps):
    app, srv = make_app(tmp_path, {"front": steps, "worker": []})
    app._turn_reminder_snap = {}
    app._turn_sched_snap = {}
    app._turn_reminder_wm = 0
    app._turn_sched_wm = 0
    return app, srv


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _turn(tmp_path, text, steps=None, mid=77):
    app, srv = _app(tmp_path, steps or [{"content": CLAIM},
                                        {"content": CLAIM}])
    try:
        run(app.handle({"text": text, "message_id": mid}))
    finally:
        srv.stop()
    return app


def test_a_claim_the_backstop_never_backed_does_not_go_out(tmp_path):
    """His words name no time, so the backstop sets nothing: the sentence the
    guard handed to it has to be judged, not trusted."""
    app = _turn(tmp_path, "remind me about the gym")
    said = _said(app)
    assert said, "nothing was said to him"
    # ASSERT ON THE STORE, NOT ON THE CORRECTION SENTENCE (gate 2, 12-17):
    # that sentence has already moved once ("did not go through" became
    # "nothing was written, so nothing changed") and will move again. What must
    # be true is that the claim he was told did not survive and no row exists.
    assert "I've set a reminder" not in said[-1], said[-1]
    assert app.store.reminders_upcoming(5) == [], "a row appeared from nowhere"


def test_a_question_about_a_reminder_does_not_let_the_claim_through(tmp_path):
    """The case that shows the arming test is looser than "a time ask": there
    is no time in this message at all, and the claim still went out unchanged
    with the deferral trace."""
    app = _turn(tmp_path, "what did I say about the reminder?", mid=78)
    said = _said(app)
    assert said, "nothing was said to him"
    assert "I've set a reminder" not in said[-1], said[-1]
    assert app.store.reminders_upcoming(5) == []


def test_a_claim_the_backstop_did_back_still_stands(tmp_path):
    """The deferral's original reason: the backstop writes the row the sentence
    describes, so the sentence is true and must not be denied. Dropping the
    deferral instead of checking it would put the false denial back."""
    app = _turn(tmp_path, "remind me at 8:15 pm to call the plumber",
                steps=[{"content": "I've set your reminder for 8:15 PM."},
                       {"content": "I've set your reminder for 8:15 PM."}],
                mid=79)
    assert len(app.store.reminders_upcoming(5)) == 1, "the backstop set nothing"
    said = _said(app)
    assert said, "nothing was said to him"
    assert "did not go through" not in said[-1], said[-1]


def test_the_deferral_is_only_allowed_where_a_backstop_follows(tmp_path):
    """A delegated answer does not run the backstop (the call is guarded on
    `not delegated`), so it may not defer to one."""
    app, srv = _app(tmp_path, [{"content": "?"}])
    try:
        app._guard_ctx = {"where": "front"}
        assert app._reminder_backstop_due() is True
        app._guard_ctx = {"where": "delegated"}
        assert app._reminder_backstop_due() is False
        app._guard_ctx = {}
        assert app._reminder_backstop_due() is False
        app._guard_ctx = None
        assert app._reminder_backstop_due() is False
    finally:
        srv.stop()


def test_the_recheck_judges_instead_of_deferring_again(tmp_path):
    """The flag is spent by the time the backstop has run, so the second pass
    cannot step back a second time - it has to decide."""
    app, srv = _app(tmp_path, [{"content": "?"}])
    try:
        app._reminder_defer_used = True
        out = app._recheck_reminder_claim(CLAIM)
        assert out != CLAIM, "the recheck left the claim alone"
        assert "I've set a reminder" not in out, out
    finally:
        srv.stop()


# ---- the store check itself (main 12-17) ----

def _due_0627(app):
    """6:27 AM in the owner's zone: the claim below names a time, so the row has
    to hold that time or the time path is never reached."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(app.cfg.timezone)).replace(
        hour=6, minute=27, second=0, microsecond=0).timestamp()


def _with_row(tmp_path, due, text="call the plumber"):
    app, srv = _app(tmp_path, [{"content": "?"}])
    rid = app.store.reminder_add(due, text)
    return app, srv, rid


def test_a_float_due_backs_the_claim_by_its_time(tmp_path):
    """The shape the product's own writers store (reminders.due is REAL)."""
    _probe, _s = _app(tmp_path, [{"content": "?"}])
    due = _due_0627(_probe)
    _s.stop()
    app, srv, _rid = _with_row(tmp_path, due)
    try:
        assert app._claim_backed_by_store(
            "I've set your reminder for 6:27 AM.") is True
    finally:
        srv.stop()


def test_an_iso_string_due_backs_the_claim_too(tmp_path):
    """The shape that threw: _tz_dt got the stored string and
    datetime.fromtimestamp refused it, so the check died and the claim was
    called unbacked. A guard that dies on one row's shape denies a true
    claim."""
    _probe, _s = _app(tmp_path, [{"content": "?"}])
    due = _due_0627(_probe)
    _s.stop()
    app, srv, rid = _with_row(tmp_path, due)
    try:
        app.store.db.execute("UPDATE reminders SET due=? WHERE id=?",
                             ("2026-12-18T06:27:00", rid))
        app.store.db.commit()
        got = app._set_things()
        assert any(isinstance(t.get("due"), str) for t in got), got
        assert app._claim_backed_by_store(
            "I've set your reminder for 6:27 AM.") is True
    finally:
        srv.stop()


def test_a_crashed_store_check_leaves_the_sentence_alone(tmp_path):
    """A check that fails closed on its own error is a machine for producing
    denials. The reply stands and the crash is traced."""
    app, srv = _app(tmp_path, [{"content": "?"}])
    try:
        def boom(claim):
            raise TypeError("'str' object cannot be interpreted as an integer")
        app._claim_backed_by_store = boom
        reply = "I've set your reminder for 6:27 AM to call the plumber."
        out = app._back_reminder_claim(reply)
        assert out == reply, "a crashed check denied a sentence: " + out
    finally:
        srv.stop()


LONG_TRUE = (
    "I've set your reminder for 8:15 PM to call the plumber. While I was in "
    "there I also checked the rest of your list: the bins go out on Thursday, "
    "the water filter check is still paused from last week, and the standing "
    "rule about 12-hour times is in force. Nothing else in your reminders "
    "changed tonight, and I did not touch the schedules.")


def test_a_true_compound_reply_reaches_the_recheck_and_stands(tmp_path):
    """The shape that proves the recheck runs: over the 220-char restate limit,
    so the ack strip and the restate drop leave it alone, it reaches
    _recheck_reminder_claim, and it comes back unchanged because the store
    holds the row it names."""
    app, srv = _app(tmp_path, [{"content": LONG_TRUE}, {"content": LONG_TRUE}])
    try:
        run(app.handle({"text": "remind me at 8:15 pm to call the plumber",
                        "message_id": 91}))
    finally:
        srv.stop()
    assert len(app.store.reminders_upcoming(5)) == 1, "the backstop set nothing"
    said = _said(app)
    assert said, "nothing was said to him"
    assert "8:15 PM" in said[-1], said[-1]


def test_what_he_has_set_survives_a_text_due(tmp_path):
    """The same crash path, on display: _set_things_line called _tz_dt on
    whatever the row held, so one text due made "what have I got set" throw."""
    _probe, _s = _app(tmp_path, [{"content": "?"}])
    due = _due_0627(_probe)
    _s.stop()
    app, srv, rid = _with_row(tmp_path, due)
    try:
        app.store.db.execute("UPDATE reminders SET due=? WHERE id=?",
                             ("2026-12-18T06:27:00", rid))
        app.store.db.commit()
        for want in ("", "today", "tomorrow"):
            out = app._set_things_line(want)
            assert isinstance(out, str) and out, (want, out)
    finally:
        srv.stop()
