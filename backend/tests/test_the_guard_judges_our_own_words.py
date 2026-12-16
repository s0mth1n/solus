"""A guard judges what the assistant asserted, not what he gave us (12-17).

Live: he sent a screenshot of this chat and asked for the text in it. Vision
worked - 505 characters in 11 seconds - and the transcription contained the
sentence "That reminder change did not go through - your reminders are
unchanged", because it was a picture of the conversation. The reminder guard
matched that sentence, treated a transcription as a claim about his reminders,
and replaced 505 characters of correct answer with its own 143.

The rule: a guard that asks "did the assistant assert this?" may only read the
words the assistant wrote. A transcription, a forwarded email, a page the model
read and a file it summarised all reach the guard as text, and none of them is
an assertion. It still has to catch our own false claims - a guard fixed by
going quiet is worse than one that fires wrongly.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import agent as agentmod  # noqa: E402
from test_core import make_app, run  # noqa: E402

# the sentence the guard fires on: a claim about a change to a reminder. (The
# box's own line, "That reminder change did not go through", is a STATE to
# _is_claim, not a claim, so it is not the right fixture here: the guard has to
# be shown a claim it really does act on.)
CLAIM = "I've moved your reminder to 8:15 PM."

# what the OCR of a screenshot of this conversation looked like: his messages
# and ours, transcribed, with the guard's own line inside it
OCR = ("Here is the text in your screenshot.\n\n"
       "you: remind me to call the plumber tomorrow at 8:15 pm\n\n"
       "solus: Checking that now. I'll send you the result when it's done.\n\n"
       "solus: " + CLAIM + "\n\n"
       "you: ok\n\n"
       "solus: Your reminder is set for tomorrow at 8:15 PM.")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app._turn_reminder_snap = {}
    app._turn_sched_snap = {}
    app._turn_reminder_wm = 0
    app._turn_sched_wm = 0
    return app, srv


def test_a_transcription_of_his_own_chat_is_not_judged(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(OCR)
        assert out == OCR, "a transcription is content he gave us, not a claim"
        assert len(out) == len(OCR)
    finally:
        srv.stop()


def test_a_quoted_email_does_not_trigger_the_guard(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = ("The email says:\n\n" + CLAIM + "\n\nNothing in it needs you "
                 "to do anything.")
        assert app._back_reminder_claim(reply) == reply
    finally:
        srv.stop()


def test_our_own_unbacked_claim_is_still_replaced(tmp_path):
    """The other direction: the guard still catches a claim WE made with
    nothing in the store behind it."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(CLAIM)
        assert "did not go through" in out, out
        assert "moved your reminder" not in out, out
    finally:
        srv.stop()


def test_the_quoted_text_survives_our_claim_being_replaced(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = (CLAIM + "\n\nThe email says:\n\n" + CLAIM)
        out = app._back_reminder_claim(reply)
        assert "did not go through" in out
        assert "The email says" in out, (
            "the quoted material he gave us must survive the guard: " + out)
        # our own sentence is gone; the quotation of the same words is his and
        # stays exactly once
        assert out.count(CLAIM) == 1, out
        assert not out.startswith(CLAIM), out
    finally:
        srv.stop()


# ---- the gate's four holes (12-17) ----

def test_an_introduction_nobody_listed_is_still_his_text(tmp_path):
    """A whitelist of cues is the same mistake as a whitelist of phrasings: one
    introduction nobody listed and the guard cuts his landlord's sentence."""
    app, srv = _app(tmp_path)
    try:
        reply = ("The forwarded note from my landlord is below:\n\n"
                 + CLAIM + "\n\nNothing there needs you to do anything.")
        out = app._back_reminder_claim(reply)
        assert out == reply, "his landlord's sentence was cut: " + out
    finally:
        srv.stop()


def test_a_list_and_a_table_survive_the_guard(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = (CLAIM + "\n\n- milk\n- bread\n- eggs\n\n"
                 "| day | cost |\n| --- | --- |\n| mon | 40 |\n| tue | 55 |")
        out = app._back_reminder_claim(reply)
        assert "did not go through" in out
        for kept in ("- milk", "- bread", "- eggs", "| mon | 40 |",
                     "| tue | 55 |"):
            assert kept in out, kept + " was destroyed: " + out
    finally:
        srv.stop()


def test_a_claim_beside_a_transcription_is_still_caught(tmp_path):
    """The image case excludes the transcription, not the whole turn: the guard
    going quiet is worse than the guard firing wrongly."""
    app, srv = _app(tmp_path)
    try:
        reply = (CLAIM + "\n\nHere is the text in your screenshot:\n\n"
                 "you: remind me to call the plumber\n\n"
                 "solus: Checking that now. I'll send you the result when "
                 "it's done.")
        out = app._back_reminder_claim(reply)
        assert "did not go through" in out, out
        assert "you: remind me to call the plumber" in out, out
    finally:
        srv.stop()


def test_a_claim_said_twice_is_removed_twice(tmp_path):
    app, srv = _app(tmp_path)
    try:
        reply = CLAIM + " " + CLAIM
        out = app._back_reminder_claim(reply)
        assert "moved your reminder" not in out, out
        assert out.count("did not go through") == 1, out
    finally:
        srv.stop()


def test_the_guard_is_reached_by_the_real_reply_path(tmp_path):
    """Every case the gate drove called the guard directly. This drives the
    path a reply really takes and looks for the guard's own trace, because a
    guard nobody reaches is a guard that does nothing."""
    app, srv = make_app(tmp_path, {"front": [{"content": CLAIM}]})
    try:
        app._turn_reminder_snap = {}
        app._turn_sched_snap = {}
        app._turn_reminder_wm = 0
        app._turn_sched_wm = 0
        seen = []
        real = app.trace

        def spy(ev, *a, **k):
            seen.append(ev)
            return real(ev, *a, **k)
        app.trace = spy
        run(app.handle({"text": "hello there", "message_id": 1}))
        assert "reminder_claim_unbacked" in seen, (
            "the guard never ran on a real reply: " + repr(seen[-12:]))
    finally:
        srv.stop()
