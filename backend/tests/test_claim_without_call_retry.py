"""A claim with no tool call behind it gets one more turn (12-17).

THE SHAPE THE BOX HIT, measured on bd13f357: his chat already contained the
guard's correction sentence four or five times, because the guard had written
it there on earlier turns. Ask "remind me to check the box at 12:30 every
day" again and the turn came back with effort_tier simple, light=false,
offered_n 30, tool_calls 0, no schedules row, and the sentence again. The
same ask on a clean DB calls the tool and writes the row.

So a clean fixture proves nothing here, which is why every test below seeds
the history with that sentence first. What the retry does is not teach the
model anything: it gives the turn one more pass with the tools in front of it
and says out loud that the answer described an outcome instead of calling
for it.

WHAT THIS CANNOT SAY: a scripted model shows the retry fires and that the
call it then makes writes the row. It cannot show the real model obeys on
that contaminated history; that is the box.
"""
import asyncio
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402
from solus.agent import CHAT_SESSION  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 23, 50, tzinfo=IST)
ASK = "remind me to check the box at 12:30 every day"

# the guard's own line, as it sits in his history
CORRECTION = ("I did not change your reminders: nothing was written, so "
              "nothing changed.")


def _drive(tmp_path, ask, steps, history=5, stub_say=True, mid=1):
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    for _ in range(history):
        app.store.add_message(CHAT_SESSION, "user", ask)
        app.store.add_message(CHAT_SESSION, "assistant", CORRECTION)
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    said = []

    async def say(t, reply_to=None, **kw):
        said.append(t)
        return await orig_say(t, reply_to=reply_to, **kw)
    orig_say = app._say
    if stub_say:
        app._say = say

    async def go():
        await app.handle({"text": ask, "message_id": mid})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, srv, events, said


def test_his_contaminated_history_still_sets_the_reminder(tmp_path):
    """THE ACCEPTANCE SHAPE (main 12-17). Acceptance copied his store twice:
    with his history intact the same sentence made no call and wrote no row;
    with only the messages table emptied it called set_reminder and wrote one.
    So the history is what vetoes the call, and the answer is not to clear it.

    Here the history carries the guard's sentence five times, the model is
    scripted to answer with that sentence and never call anything - the worst
    case, and the one his chat actually produced - and the reminder must still
    land, because the product parsed the ask itself.
    """
    app, srv, events, said = _drive(tmp_path, ASK, [{"content": CORRECTION}] * 3,
                                    stub_say=False)
    fired = [f for e, f in events if e == "deterministic_reminder"]
    assert fired, ("the parse was left to the model on a history that vetoes "
                   "it: " + str([e for e, _f in events][-12:]))
    rows = app.store.db.execute(
        "SELECT text, every_seconds, cron, next_due FROM schedules").fetchall()
    assert len(rows) == 1, [dict(r) for r in rows]
    assert rows[0]["cron"] == "30 12 * * *", dict(rows[0])
    # B (main 12-17): a resolved recurrence must not also land as a one-shot.
    # The old path rewrote a cadence into "an hour out" and wrote a reminder
    # row, so the same ask produced a promise in two shapes; neither table
    # may hold a second row for it.
    assert app.store.db.execute(
        "SELECT id FROM reminders").fetchall() == [], (
            "the cadence also landed as a one-shot reminder")
    # the product's own sentence, not the model's: the scripted model only
    # ever said the guard's line, and that must not be what he reads
    # THE TRANSPORT, NOT _say (gate 12-17): the block said the line and the
    # reply path said the same line again, and a test that stubbed _say
    # recorded the same string twice and called it one answer.
    said = [b for k, b in app.tg.sent if k == "text"]
    assert len(said) == 1, said
    assert said, "nothing was said at all"
    assert said[-1] != CORRECTION, said
    assert "12:30" in said[-1], said


def test_a_parse_that_did_not_resolve_leaves_the_turn_to_the_model(tmp_path):
    """The other side: no resolved time, no product reminder. "remind me to
    check the box" has no time, so _recurrence_from_turn is None and the
    model gets the turn exactly as before - this must not become a way to set
    reminders nobody asked for."""
    app, srv, events, said = _drive(tmp_path, "remind me to check the box",
                              [{"content": "When would you like that?"}])
    assert not [f for e, f in events if e == "deterministic_reminder"]
    rows = app.store.db.execute("SELECT text FROM schedules").fetchall()
    assert rows == [], [dict(r) for r in rows]
    assert srv.requests, "the model was never given the turn"


def test_a_bare_number_is_not_a_time_for_the_product_either(tmp_path):
    """"every day 8 times" resolves to no time, so it is not a reminder."""
    app, srv, events, said = _drive(tmp_path, "remind me every day 8 times",
                              [{"content": "Do you mean a time?"}])
    assert not [f for e, f in events if e == "deterministic_reminder"]
    rows = app.store.db.execute("SELECT text FROM schedules").fetchall()
    assert rows == [], [dict(r) for r in rows]


def test_a_cadence_the_model_offered_for_an_untimed_ask_is_refused(tmp_path):
    """THE NEGATIVE BASELINE (main 12-17). On a copy of his store, "remind me
    to check the box" - no time in it - came back as set_reminder with
    when="every day at 12:30", and that 12:30 was not in his message: it was
    two rows up, in the message the product had already told him did not go
    through. A row was written for a promise he never made.

    So a cadence has to be in HIS words. The model may still be reached (an
    untimed ask is a question worth asking), but the answer is a question,
    never a row.
    """
    app, srv, events, said = _drive(
        tmp_path, "remind me to check the box",
        [{"tool_calls": [("set_reminder", {"when": "every day at 12:30",
                                           "text": "check the box"})]},
         {"content": "What time should I set it for?"}])
    assert srv.requests, "the untimed ask never reached the model"
    assert app.store.db.execute(
        "SELECT id FROM schedules").fetchall() == []
    # NO CADENCE ROW. A reminder row is allowed only as the short default
    # this lane has always used for an untimed ask (an hour out, no cron) -
    # what must never appear is a row built from the model's invented
    # "every day at 12:30", which is what acceptance found on his store.
    # THE ROW, AND ONLY THE ROW (gate 12-17, twice). The first version looked
    # for "every day" in the reminder's text and passed on the defect's own
    # row, because the cadence is stripped from the text. The second pinned
    # the due to about an hour out and passed on it too, because the default
    # path writes exactly that row - the comment said so and then asserted it.
    # The harm is the row existing at all: a reminder he never asked for is a
    # promise, whenever it is due. So the table is empty, and nothing weaker.
    rows = app.store.db.execute("SELECT text, due FROM reminders").fetchall()
    assert rows == [], ("a reminder row was written for an ask that gave no "
                        "time: " + str([dict(r) for r in rows]))
    refused = [f for e, f in events if e == "tool_call"
               and not f.get("ok")]
    assert refused, ("a cadence that was never in his message wrote a row: "
                     + str([e for e, _f in events][-12:]))


# THE CLAIM-WITHOUT-CALL RETRY, RE-POINTED (gate 12-17). The three tests below
# are the original three for the non-light retry, kept rather than deleted: the
# mechanism is still live and the only other coverage anywhere is the light arm
# in test_light_turn, which is a different flag. They used the cadence ask,
# which the deterministic path now answers before the model, so they use an ask
# with a time and no cadence - the gate does not fire, the model gets the turn,
# and a one-shot reminder is what the call writes.
ASK_ONCE = "remind me tomorrow at 12:30 to check the box"


def test_a_claim_with_no_call_is_re_run_and_the_call_writes_the_row(tmp_path):
    app, srv, events, said = _drive(
        tmp_path, ASK_ONCE,
        [{"content": CORRECTION},
         {"tool_calls": [("set_reminder", {"text": "check the box"})]},
         {"content": "Set for tomorrow at 12:30."}])
    fired = [f for e, f in events if e == "claim_without_call_retry"]
    assert fired, ("the unbacked claim was answered as if it were a reply: "
                   + str([e for e, _f in events][-12:]))
    assert len(srv.requests) >= 2, "no second request reached the model"
    body = srv.requests[1]
    sent = " ".join(str(m.get("content") or "")
                    for m in (body.get("messages") or []))
    assert "without calling any tool" in sent, sent[-600:]
    assert body.get("tools"), "the retry went out with no tools to call"
    calls = [f for e, f in events if e == "tool_call"]
    assert [c for c in calls if c.get("tool") == "set_reminder"], calls
    rows = app.store.db.execute("SELECT text FROM reminders").fetchall()
    assert rows, ("the unbacked claim produced no reminder: "
                  + str([e for e, _f in events][-12:]))


def test_the_retry_is_bounded_to_one_per_turn(tmp_path):
    """Two claims in a row must not become a loop: the second claim stands
    (wrong, and the guard still backstops it) rather than re-asking forever."""
    app, srv, events, said = _drive(
        tmp_path, ASK_ONCE,
        [{"content": CORRECTION}, {"content": CORRECTION},
         {"content": CORRECTION}, {"content": CORRECTION}])
    fired = [f for e, f in events if e == "claim_without_call_retry"]
    assert len(fired) == 1, fired
    assert len(srv.requests) <= 3, len(srv.requests)


def test_a_turn_that_called_a_tool_is_not_re_run(tmp_path):
    """A real call followed by a sentence about what it did is an answer, not
    a claim: re-running it would double the work."""
    app, srv, events, said = _drive(
        tmp_path, ASK_ONCE,
        [{"tool_calls": [("set_reminder", {"text": "check the box"})]},
         {"content": "Done: check the box tomorrow at 12:30."}])
    assert not [f for e, f in events if e == "claim_without_call_retry"]
    rows = app.store.db.execute("SELECT text FROM reminders").fetchall()
    assert rows, [e for e, _f in events][-10:]


def _no_row(app):
    return (app.store.db.execute("SELECT id FROM schedules").fetchall() == []
            and app.store.db.execute("SELECT id FROM reminders").fetchall()
            == [])


def test_a_question_about_a_reminder_never_writes_one(tmp_path):
    """THE GATE'S THREE SHAPES (12-17). The first cut of the deterministic path
    used tools._reminder_asked as the gate, which answers "does this message
    name a reminder" - the right question inside the tool, where the model
    still decides, and the wrong one for a gate that writes a row. These three
    wrote a schedule on that branch and must never again: a question is a
    question, and a statement about a reminder that already exists is not an
    ask to set one."""
    NOT_A_REQUEST = ("what is my reminder at 12:30 every day?",
                     "why didn't my reminder at 12:30 every day fire?",
                     "I already have a reminder at 12:30 every day",
                     # the gate's next four: none is a request, and each
                     # wrote a row with the complaint as the reminder's text
                     "reminders at 12:30 every day annoy me",
                     "the reminder at 12:30 every day is wrong",
                     "my reminder at 12:30 every day is annoying",
                     "reminders at 12:30 every day are useless")
    for ask in NOT_A_REQUEST:
        app, srv, events, said = _drive(tmp_path / ask[:6].replace(" ", "_"),
                                        ask, [{"content": "Nothing is set."}])
        assert not [f for e, f in events if e == "deterministic_reminder"], (
            ask, [e for e, _f in events][-10:])
        assert _no_row(app), (ask, "a row was written for a question")
    # WHAT THIS DOES NOT PIN, and should: whether the model gets them. Two of
    # these are answered by a lane before the turn - a question about
    # reminders by the list lane, and "reminders ... are useless" by the same
    # one - with a true line and no row. That is not this bug (no row, nothing
    # false), but a statement answered with a list is its own row in the same
    # family, and it is not fixed here.


def test_a_stripped_ack_never_leaves_half_a_sentence():
    """C (main 12-17), from the user's side. The tool's ack goes out when the
    row is written, so a reply that repeats it is stripped - and the strip left
    "And I offered to move it if you want a different time." as the answer: a
    clause with no subject, half a sentence, delivered as the whole of it.
    A remainder that cannot stand alone is dropped, not repaired."""
    from solus.agent import _strip_reminder_ack as strip
    compound = ("Reminder set for 12:30 every day. And I offered to move it "
                "if you want a different time.")
    assert strip(compound) == "", strip(compound)
    assert strip("Reminder set for 12:30 every day.") == ""
    # a second, whole answer is still delivered
    assert strip("Reminder set for 12:30 every day. Your dentist is at 4.") \
        == "Your dentist is at 4."
    # nothing to strip, nothing changed
    assert strip("Your dentist is at 4.") == "Your dentist is at 4."


def test_the_turn_never_delivers_half_a_sentence(tmp_path):
    """The same defect through the real path: a model reply that repeats the
    ack and then adds a clause, on a turn where the tool already acknowledged.
    What he reads must be a sentence or nothing, never a fragment."""
    app, srv, events, said = _drive(
        tmp_path, ASK_ONCE,
        [{"tool_calls": [("set_reminder", {"text": "check the box"})]},
         {"content": "Reminder set for tomorrow at 12:30. And I offered to "
                     "move it if you want a different time."}])
    for text in [b for k, b in app.tg.sent if k == "text"]:
        assert not re.match(r"(?i)^(and|but|or|so|then|also)\b", text.strip()), \
            text


def test_a_string_message_id_still_counts_as_answered(tmp_path):
    """The ack is written as int(_current_msg_id or 0) and the reply-drop
    compares int(reply_to or 0); the never-silent guards compared reply_to
    raw. So a turn whose message id arrived as a string did not match, and
    the failure sentence came back - the same bug, silently, which is the
    worst shape for a fix to fail in. One booking, one sentence, whatever
    shape the id arrives in."""
    app, srv, events, said = _drive(tmp_path, ASK, [{"content": CORRECTION}] * 3,
                                    stub_say=False, mid="1")
    assert [f for e, f in events if e == "deterministic_reminder"]
    said = [b for k, b in app.tg.sent if k == "text"]
    assert len(said) == 1, said
    assert "12:30" in said[0], said


def test_the_strip_never_removes_the_only_sentence_that_says_it_was_set():
    """THE DEPLOYED-HEAD DEFECT (main 12-17). His line was "Reminder set for
    60 minutes from now, you didn't give a time, so that's the default. Want me
    to move it to a specific time?" and the stripper removed the first
    sentence, leaving the question. He was asked about a time while a reminder
    he had never been told about sat an hour out: the stripped sentence was the
    only thing that said it had been booked.

    The rule: the stripper may drop a repeated ack, and it must never drop the
    only sentence that says something was set. A remainder that asks a
    question and states no setting of its own cannot stand as the answer, so
    the reply is left whole - and the guard reads the remainder's shape, not
    the words in it, because a question about a reminder says "reminder".
    """
    from solus.agent import _strip_reminder_ack as strip
    deployed = ("Reminder set for 60 minutes from now, you didn't give a time, "
                "so that's the default. Want me to move it to a specific "
                "time?")
    assert strip(deployed) == deployed, strip(deployed)
    # the three strings gate 7 named: each remainder is a question that names
    # the reminder or a time and states no setting of its own
    for line in [
        "Reminder set for 60 minutes from now. Want me to move the reminder "
        "to a specific time?",
        "Reminder set for 12:30. Do you want it at 7 instead?",
        "Reminder set for 12:30. Want it at 7?",
    ]:
        assert strip(line) == line, (line, strip(line))
    # a remainder that DOES state a setting is still a fine answer on its own
    assert strip("Reminder set for 12:30. I've set one for 7 as well.") \
        == "I've set one for 7 as well."
    assert strip("Reminder set for 12:30 every day. Your dentist is at 4.") \
        == "Your dentist is at 4."
    # and a repeated ack with a fragment behind it is still dropped
    assert strip("Reminder set for 12:30 every day. And I offered to move it "
                 "if you want a different time.") == ""
