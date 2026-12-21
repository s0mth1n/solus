"""A turn that already acted is not offered for a re-run (issue #79).

Measured at 74856faa: "remind me in two hours to stretch my legs", the turn
sets the reminder and the process is killed while the reply is still being
written. At boot the chat says "I restarted before I started: ... Say the
word and I'll start it." - about a turn that had already done its work - and
"yes" re-runs the whole message:

    reminders: [(1, 'stretch my legs', 6:07 PM),
                (2, 'in two hours to stretch my legs', 6:09 PM)]

Two live reminders for one ask. The replay is not his approval of a second
reminder; it is the first one spent again.

What the record already holds at boot is the answer: the turn that was cut
has a row in `turns`, and anything it did that leaves a row leaves one in
`actions` (a reminder, a memory write, a schedule) after that row's ts. A card
it put up is still in the outbox as an unanswered approval. So the boot can
say which of the three happened - it asked him something, it did something,
or it never began - instead of calling every one of them "before I started".

The honest offer must survive: a message that was cut before its turn began
has done nothing, and "Say the word and I'll start it" is true for it.

These go through a real restart: two apps, one data dir, nothing carried in
memory from the first.
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from test_core import make_app, run

ASK = "remind me in two hours to stretch my legs"


def _texts(app):
    return " ".join(t for k, t in app.tg.sent if k == "text")


def _texts_after(app, n):
    """The texts sent after the first `n` - what this turn said."""
    return " ".join(t for k, t in app.tg.sent[n:] if k == "text")


def _cut_mid_reply(tmp_path, ask=ASK):
    """One app that sets a reminder and then dies mid-reply.

    The reply step sleeps, the turn is cancelled the way a kill cancels it,
    and the message is left in the in-flight record exactly as the poll
    handler writes it - the record a killed process leaves behind.
    """
    script = {"front": [
        {"tool_calls": [("set_reminder",
                         {"text": "stretch my legs", "when": "in 2 hours"})]},
        {"content": "Reminder set.", "delay": 5},
    ]}
    app1, srv1 = make_app(tmp_path, script)
    app1._pending("add", 1, ask)          # what the poll handler writes first
    try:
        run(asyncio.wait_for(
            app1.handle({"text": ask, "message_id": 1}), timeout=4))
    except (asyncio.TimeoutError, TimeoutError):
        pass
    else:                                  # the mock was faster than the kill
        pytest.fail("the reply did not hang, so nothing was cut")
    finally:
        srv1.stop()
    assert len(app1.store.reminders_upcoming(5)) == 1, \
        "the reminder was not set before the kill, so there is nothing to cut"
    # the process died with the message still in flight
    app1._pending("add", 1, ask)
    return app1


def test_a_restart_after_a_reminder_does_not_set_it_again(tmp_path):
    app1 = _cut_mid_reply(tmp_path)
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        run(app2._boot_recovery())
        said = _texts(app2)
        # the line names what the turn did, and never claims it had not begun
        assert "before I started" not in said, said
        assert "reminder" in said.lower(), said
        assert "stretch my legs" in said, said
        n = len(app2.tg.sent)
        run(app2.handle({"text": "yes", "message_id": 2}))
        assert len(app2.store.reminders_upcoming(5)) == 1, \
            "one ask produced two reminders"
        after = _texts_after(app2, n)
        assert "already" in after.lower(), after
    finally:
        srv2.stop()


def test_a_number_after_the_restart_does_not_run_the_turn_again(tmp_path):
    """The number he is holding was never an answer to the restart: it is
    not the word that re-runs the turn, and nothing numbered is open."""
    app1 = _cut_mid_reply(tmp_path)
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        run(app2._boot_recovery())
        n = len(app2.tg.sent)
        run(app2.handle({"text": "yes 1", "message_id": 3}))
        assert len(app2.store.reminders_upcoming(5)) == 1, \
            "a number bought a second reminder"
        after = _texts_after(app2, n)
        assert after.strip(), "the number was spent in silence"
        assert ("numbered" in after.lower()
                or "already" in after.lower()), after
    finally:
        srv2.stop()


def test_the_boot_line_about_a_turn_that_asked_is_not_before_i_started(tmp_path):
    """A turn that put a card up had started. The card notice is its own
    line; this one must not call the turn unstarted, and must not offer to
    start it again."""
    from solus import appapi
    ask = "message Priya to say I'll be 10 minutes late"
    app1, srv1 = make_app(tmp_path, [])
    app1._pending("add", 1, ask)
    app1.store.turn_begin("tg:1", ask, 1)      # the turn that put it up
    appapi.register(app1).emit(
        "approval", approval={"id": "ap-1000000079", "summary": ask})
    srv1.stop()
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        run(app2._boot_recovery())
        said = _texts(app2)
        assert "not open any more" in said, said
        assert "before I started" not in said, said
        n = len(app2.tg.sent)
        run(app2.handle({"text": "yes", "message_id": 2}))
        after = _texts_after(app2, n)
        assert "message Priya" not in after, \
            "the word re-ran a turn that had already asked"
    finally:
        srv2.stop()


def test_a_message_cut_before_its_turn_began_keeps_the_offer(tmp_path):
    """The other side of the rule: nothing was done, so starting it is the
    true thing to offer, and the word still starts it."""
    app1, srv1 = make_app(tmp_path, [])
    app1._pending("add", 1, "write a one-page history of the bicycle")
    srv1.stop()
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        run(app2._boot_recovery())
        said = _texts(app2)
        assert "before I started" in said, said
        n = len(app2.tg.sent)
        run(app2.handle({"text": "yes", "message_id": 2}))
        assert json.loads(app2.store.kv_get("text_offer", "null")) is None
        assert _texts_after(app2, n).strip(), "the word started nothing"
    finally:
        srv2.stop()


def test_the_same_words_twice_are_not_one_message(tmp_path):
    """The turn is found by message id, not by the words.

    He repeats himself constantly: the same sentence sent yesterday and again
    today is two messages with two turns. A lookup by text hands the second
    one the first one's work - the boot then names a reminder that is not this
    message's and withholds the rerun it owes him. Here yesterday's message
    set a reminder; today's was cut before its turn began, and it must be
    offered its own rerun and told nothing about yesterday's reminder.
    """
    ask = "what's the weather"
    app1, srv1 = make_app(tmp_path, [])
    # yesterday: the same words, a turn that left a reminder behind
    app1.store.turn_begin("tg:1", ask, 900)
    app1.store.reminder_add(4102444800.0, "stretch my legs")
    srv1.stop()
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app2._pending("add", 901, ask)     # today's, cut before it began
        run(app2._boot_recovery())
        said = _texts(app2)
        assert "before I started" in said, said
        assert "reminder" not in said.lower(), said
        assert "stretch my legs" not in said, said
        # and the offer is real: the word runs today's message, not nothing
        assert json.loads(app2.store.kv_get("text_offer", "null")), said
    finally:
        srv2.stop()


def test_an_action_from_another_message_is_not_called_this_ones(tmp_path):
    """The action log has no per-turn key, so a row after this turn began is
    not proof this turn wrote it: another message can have set it.

    The one kind that carries the message it came from is a reminder, so that
    one is decided by `reminders.msg_id`: this message's turn began, the only
    row after it belongs to another message, so this message did nothing and
    the honest offer stands - with nothing of the other message's in it.
    """
    ask = "remind me in two hours to stretch my legs"
    app1, srv1 = make_app(tmp_path, [])
    tid = app1.store.turn_begin("tg:1", ask, 902)    # this message's turn
    app1.store.turn_close(tid, "answered")   # a line went out, then it died
    app1.store.reminder_add(4102444800.0, "buy stamps", msg_id=901)  # another
    srv1.stop()
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app2._pending("add", 902, ask)
        run(app2._boot_recovery())
        said = _texts(app2)
        assert "buy stamps" not in said, said
        assert "already ran" not in said, said
        assert "Say the word and I'll run it again." in said, said
        n = len(app2.tg.sent)
        run(app2.handle({"text": "yes", "message_id": 903}))
        after = _texts_after(app2, n)
        assert "buy stamps" not in after, after
    finally:
        srv2.stop()


def test_an_action_that_cannot_be_attributed_says_so(tmp_path):
    """A schedule carries no message id, so a row of that kind after this
    turn began cannot be called this message's work. The sentence says what
    is known, and the offer is withheld - a rerun owed and not offered is the
    error he can ask his way out of; a second execution is not."""
    ask = "write the standup notes"
    app1, srv1 = make_app(tmp_path, [])
    tid = app1.store.turn_begin("tg:1", ask, 904)
    app1.store.turn_close(tid, "answered")
    app1.store.action_log("schedule", 0, "another message's schedule")
    srv1.stop()
    app2, srv2 = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app2._pending("add", 904, ask)
        run(app2._boot_recovery())
        said = _texts(app2)
        assert "cannot tell" in said, said
        assert "already ran" not in said, said
        assert "Say the word and I'll start it." not in said, said
        n = len(app2.tg.sent)
        run(app2.handle({"text": "yes", "message_id": 905}))
        after = _texts_after(app2, n)
        assert "cannot tell" in after, after
    finally:
        srv2.stop()
