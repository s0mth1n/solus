"""One ask is answered once.

Driven, not read: a reminder ask produces two messages on the box - the
tool's own ack ("Reminder set for Fri 18 Dec, 8:15 PM: call the bank") and
then the model's line as a second message. Measured here in four shapes, and
in one of them the second line contradicts the first: the reminder exists and
the model says "I wasn't able to set that reminder."

The third message comes from the same place: anything that makes the model's
line longer than one message (a chunked answer) adds a send on top of the
ack, so one ask lands as three.

This file pins the shape as it is, so the fix has something to turn red.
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
