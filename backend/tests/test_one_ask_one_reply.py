"""One ask is answered once.

Driven, not read: a reminder ask produces two messages on the box - the
tool's own ack ("Reminder set for Fri 18 Dec, 8:15 PM: call the bank") and
then the model's line as a second message. Two shapes are pinned here, and in
one of them the second line contradicts the first: the reminder exists and
the model says "I wasn't able to set that reminder."

The third message comes from the same place: anything that makes the model's
line longer than one message (a chunked answer) adds a send on top of the
ack, so one ask lands as three.

Both tests were red on main and are green with the fix: the ack and the model's
line leave as one message, and a line that contradicts the ack does not go out.
"""

import asyncio

from test_core import make_app

ASK = "remind me at 8:15 pm tomorrow to call the bank"


def _drive(tmp_path, answer, ask=ASK):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send
    try:
        asyncio.run(app.handle({"text": ask, "message_id": 910}))
        asyncio.run(asyncio.sleep(0.4))
    finally:
        srv.stop()
    return sent


def test_a_reminder_ask_does_not_send_the_model_line_as_a_second_message(
        tmp_path):
    sent = _drive(tmp_path, "MODEL ANSWER")
    assert len(sent) == 1, ("one ask produced %d messages: %r"
                            % (len(sent), sent))
    # ONE MESSAGE, AND IT SAYS WHAT WAS SET. Without this the test passes when
    # the ack is simply dropped and only the model's line goes out - which is
    # a lost ack, not a merged one (found by mutation: removing the merge left
    # this test green).
    assert "Reminder set for" in sent[0], sent[0]
    assert "MODEL ANSWER" in sent[0], sent[0]


def test_the_second_line_cannot_contradict_the_first(tmp_path):
    """The reminder was set and the model said it was not: two messages that
    disagree about one ask is the worst shape of the same defect."""
    sent = _drive(tmp_path, "I wasn't able to set that reminder.")
    assert len(sent) == 1, ("one ask produced %d messages: %r"
                            % (len(sent), sent))
    # A COUNT IS NOT THE CONTRACT (gate 6, 12-17): with the contradiction check
    # removed the denial shipped and the ack was lost, and len()==1 still held.
    # The message has to be the true one.
    assert "Reminder set for" in sent[0], sent[0]
    assert "wasn't able to" not in sent[0], sent[0]


def test_a_long_answer_does_not_add_a_third_message(tmp_path):
    """The chunked-answer case: an answer too long for one message used to add a
    send on top of the ack, so one ask landed as three. The ack rides with the
    answer, and no line denies the reminder."""
    sent = _drive(tmp_path, "x" * 9000)
    # THE NAME HAS TO BE TRUE (gate 6, 12-17): without this, a second or third
    # message that repeats the answer and denies nothing passed the test.
    assert len(sent) == 1, ("one ask produced %d messages: %r"
                            % (len(sent), sent))
    assert "Reminder set for" in sent[0], sent[0][:80]
    assert not any("wasn't able" in m for m in sent), sent[:2]


def test_a_refused_reply_is_not_an_answer(tmp_path):
    """A REFUSED SEND IS NOT AN ANSWER (12-17). The transport says so by
    RETURNING False - not by raising, which was already handled - and the
    reply path threw the answer away: it marked the message answered and put
    it in _acted, so no later turn could answer it, and _ensure_the_turn_spoke
    could not rescue it because that only rescues a merge. He got nothing and
    the product believed he had been told."""
    import asyncio
    app, srv = make_app(tmp_path, {"front": [
        {"content": "The plan is to move the table first."}]})
    traced = []
    orig = app.trace
    app.trace = lambda e, **f: (traced.append(e), orig(e, **f))

    async def refuse(t, *a, **k):
        return False

    app.tg.send = refuse
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "what is the plan?", "message_id": 7}), 30))
        assert "reply_send_refused" in traced, traced[-12:]
        # _acted is not the signal here: the reaction path marks the message
        # as dealt with whether or not the reply arrived. What must not happen
        # is the turn believing it answered - and, once the row is written
        # only on a send that went, a conversation claiming he was told.
        assert app.__dict__.get("_last_answered_mid", 0) != 7, (
            "the message was marked answered although nothing reached him")
        rows = app.store.db.execute(
            "SELECT content FROM messages WHERE role='assistant'").fetchall()
        assert not any("move the table first" in (r["content"] or "")
                       for r in rows), [dict(r) for r in rows]
    finally:
        srv.stop()


def test_a_refused_ack_is_not_a_reason_for_silence(tmp_path):
    """THE ACK IS ONLY AN ACK IF IT LANDED (12-17). _say returns what the
    transport said - the message id it went out with, or False when it was
    refused - and the ack site used to throw that away and set the flag
    anyway. Measured on main with the transport refusing the ack: the reminder
    row was written, _reminder_acked was True, and he got NOTHING - the reply
    path stripped the model's copy as a repeat and the never-silent guard
    stood down because of the same flag. One reminder, one message, and the
    message has to be the one that actually went out."""
    import asyncio
    app, srv = make_app(tmp_path, {"front": [
        {"content": "Reminder set for tomorrow at 12:30 PM: check the box"}]})
    calls = {"n": 0}
    orig = app.tg.send

    async def flaky(t, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return False            # the transport refuses the first send
        return await orig(t, *a, **k)

    app.tg.send = flaky
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "remind me to check the box at 12:30",
             "message_id": 1}), 30))
        texts = [t for t in app.tg.sent]
        assert texts, "the reminder was set and he was told nothing at all"
        assert len(texts) == 1, texts
        assert "Reminder set" in str(texts[0]), texts
    finally:
        srv.stop()

def test_the_contradiction_never_rides_along_with_the_ack(tmp_path):
    """The same count, one step further: the single message says the reminder
    is set and does not also say it was not."""
    sent = _drive(tmp_path, "I wasn't able to set that reminder.")
    joined = "\n".join(sent)
    assert "Reminder set for" in joined, sent
    assert "wasn't able" not in joined, sent


def _drive_ids(tmp_path, answer, ask=ASK, mid=910):
    """The same drive, keeping the message id each send answers."""
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append((str(t), k.get("reply_to")))
        return await orig(t, *a, **k)
    app.tg.send = send
    try:
        asyncio.run(app.handle({"text": ask, "message_id": mid}))
        asyncio.run(asyncio.sleep(0.4))
    finally:
        srv.stop()
    return sent


def test_the_ack_rides_with_the_message_that_asked(tmp_path):
    """THE ACK IS KEYED ON THE MESSAGE, NOT ON A FLAG (12-17). One message
    leaves, it carries the ack and the answer, and it answers the message that
    asked - an ack that cannot name its message is how the tool's line and the
    model's line ended up in two bubbles."""
    sent = _drive_ids(tmp_path, "MODEL ANSWER", mid=910)
    assert len(sent) == 1, sent
    text, reply_to = sent[0]
    assert "Reminder set for" in text and "MODEL ANSWER" in text, text
    assert reply_to == 910, reply_to

def test_a_refused_reply_is_not_retried_in_the_turn(tmp_path):
    """THE TRANSPORT'S FAILURE IS NOT ONE KIND (12-17), so the reply path does
    not retry it.

    send() returns None for a refusal it knows about (no target, emoji-only
    text, a rejected payload) AND for a request that may have been submitted
    and whose answer was lost - _post_quiet swallows the timeout and returns
    None, and a dropped socket after the bytes went out looks identical. A
    second attempt on that None duplicates a line he already has, which is
    worse than a silence the transport can still fix: every failed send is
    already queued (_queue) and handed over by the next one that works, with
    its own lead-in line.

    So the property is the count: one attempt, and the recovery is the
    transport's outbox, not a second call from here."""
    import asyncio
    app, srv = make_app(tmp_path, {"front": [
        {"content": "The plan is to move the table first."}]})
    app.cfg.send_retry_delay = 0
    calls = []

    async def refuse(t, *a, **k):
        calls.append(str(t))
        return None                  # the real transport's failure value

    app.tg.send = refuse
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "what is the plan?", "message_id": 9}), 30))
        assert len(calls) == 1, calls
        assert app.__dict__.get("_last_answered_mid", 0) != 9, (
            "a refused reply was recorded as answered")
    finally:
        srv.stop()


def _app(tmp_path, answer="MODEL ANSWER"):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    return app, srv


def test_acks_held_for_other_messages_go_out_on_their_own(tmp_path, monkeypatch):
    """THE ALONE PATH, which nothing in the tree covered (gate 2, 12-17).

    It only runs when the turn is answering a message that is not the one the
    ack was held for, and the front turn always answers the id it acked - so
    the held ids are seeded at the backstop, which is the only writer. Two
    held ids and a reply for neither: each ack goes out once, under its own
    id, and the reply does not swallow them."""
    app, srv = _app(tmp_path)

    async def seeding_backstop(text, reply=""):
        app._reminder_ack_mids.update({901, 902})
        app._reminder_ack_lines[901] = "Reminder set for Mon 21 Dec, 7:00 AM: a"
        app._reminder_ack_lines[902] = "Reminder set for Tue 22 Dec, 7:00 AM: b"

    monkeypatch.setattr(app, "_reminder_backstop", seeding_backstop)
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append((str(t), k.get("reply_to")))
        return await orig(t, *a, **k)
    app.tg.send = send
    try:
        asyncio.run(app.handle({"text": "hello there", "message_id": 903}))
        asyncio.run(asyncio.sleep(0.3))
    finally:
        srv.stop()
    acked = [(t, rt) for t, rt in sent if t.startswith("Reminder set for")]
    assert [rt for _t, rt in acked] == [901, 902], sent
    assert app._reminder_ack_lines == {}, app._reminder_ack_lines


def test_a_message_that_already_got_its_ack_is_not_acked_again(tmp_path):
    """The one way an id could be re-held after delivery: a second backstop
    run for the same message. Until now the only guard was that the backstop
    runs once per turn, which is structural rather than asserted - and a
    second run also writes a SECOND reminder row, so the guard is not only
    about the sentence."""
    app, srv = _app(tmp_path)
    ask = "remind me at 8:15 pm tomorrow to call the bank"
    try:
        app._reminder_ack_mids = set()
        app._reminder_ack_lines = {}
        app._current_msg_id = 910
        asyncio.run(app._reminder_backstop(ask, "MODEL ANSWER"))
        assert app._reminder_ack_lines, "the ack was not held at all"
        app._reminder_ack_lines.pop(910)          # the alone path delivered it
        asyncio.run(app._reminder_backstop(ask, "MODEL ANSWER"))
        assert app._reminder_ack_lines == {}, (
            "a message that already got its ack was acked again: %r"
            % (app._reminder_ack_lines,))
        rows = [r["text"] for r in app.store.db.execute(
            "SELECT text FROM reminders").fetchall()]
        assert rows == ["call the bank"], rows
    finally:
        srv.stop()
