"""A reply that restates the reminder keeps the sentences that are not the restate.

The backstop composes the ack and the reply path decides whether the model's
line goes out beside it. Both asked _reminder_restate_or_fail about the WHOLE
reply, so one restate sentence took everything else with it: measured on the
deployed head (12-17), "The bank opens at nine. Reminder set for tomorrow at
8:15 PM." reached him as the ack alone, while the same two sentences the other
way round kept the bank. Position deciding whether his content lived is the
tell that the predicate was the defect, not a design choice.

Both directions stay pinned: a reply with substance keeps it in one message,
and a bare restate still drops to the ack alone.
"""

import asyncio

from test_core import make_app

ASK = "remind me at 8:15 pm tomorrow to call the bank"
ACK_LEAD = "Reminder set for"


def _turn(tmp_path, answer):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    try:
        asyncio.run(app.handle({"text": ASK, "message_id": 4242}))
        asyncio.run(asyncio.sleep(0.4))
    finally:
        srv.stop()
    return [t for _c, t in app.tg.sent]


def test_a_fact_before_the_restate_survives_it(tmp_path):
    sends = _turn(tmp_path, "The bank opens at nine. "
                            "Reminder set for tomorrow at 8:15 PM.")
    assert len(sends) == 1, sends
    assert "The bank opens at nine." in sends[0], sends
    assert ACK_LEAD in sends[0] and "call the bank" in sends[0], sends


def test_a_fact_after_the_restate_survives_it(tmp_path):
    sends = _turn(tmp_path, "Reminder set for tomorrow at 8:15 PM. "
                            "The bank opens at nine.")
    assert len(sends) == 1, sends
    assert "The bank opens at nine." in sends[0], sends
    assert ACK_LEAD in sends[0] and "call the bank" in sends[0], sends


def test_a_bare_restate_still_drops_to_the_ack_alone(tmp_path):
    sends = _turn(tmp_path, "Done. I've set a reminder for tomorrow at 8:15 PM.")
    assert len(sends) == 1, sends
    assert sends[0].startswith(ACK_LEAD), sends
    assert "Done" not in sends[0], sends


def test_a_denial_inside_a_longer_answer_loses_only_the_denial(tmp_path):
    sends = _turn(tmp_path, "I wasn't able to set that reminder. "
                            "The bank opens at nine.")
    assert len(sends) == 1, sends
    assert "able to set" not in sends[0], sends
    assert "The bank opens at nine." in sends[0], sends
