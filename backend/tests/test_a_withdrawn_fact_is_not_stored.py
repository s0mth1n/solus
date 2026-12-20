"""A fact he takes back in the same breath is not stored (#286, 12-19).

THE TURN, measured on aa87d2c0 with the fakes: he says

  my bike service is due on 3 Jan, forget that

and the model answers without calling the forget tool. The turn ends with
`his bike service is due on 3 Jan` in `memory`, and nothing in the row says he
had taken it back. A wrong sentence is one turn; a wrong memory comes back
later, cited, and the only way to find it is to remember having asked.

WHY THE EXISTING SKIP MISSED IT: the extractor's skip is `_FORGET_CUE`, which
is anchored at the start of the message - that anchoring is what keeps
"don't forget the milk" a keep rather than a delete. So the anchored form
("forget that my bike service is due on 3 Jan") was already handled, and a
forget that comes after the thing it withdraws was not.

WHAT DECIDES IT NOW: `_forget_withdraws`, a deictic forget that has words
before it. Position is the whole test - "forget it, my flight is at 6pm" opens
with a topic change and the flight is a fact to keep. Both shapes go through
`_forget_instruction`, so the extractor skip and the stated-not-stored check
answer the same turn the same way (that disagreement was #27).

THE TRADE-OFF, ON THE RECORD: when a withdrawal follows content in the same
message, nothing from that message is stored. The product cannot tell which
part he meant, and a memory he did not want is the error that saying it again
cannot correct.
"""
import asyncio

from test_core import make_app, run
from solus import agent as A

WITHDRAWN = "my bike service is due on 3 Jan, forget that"
TOPIC_CHANGE = "forget it, my flight is at 6pm"
STATEMENT = "my bike service is due on 3 Jan"
NOT_KEPT = "did not keep what you told me"


def _turn(tmp_path, text, fact="his bike service is due on 3 Jan"):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}],
        "memory": [{"content": "fact: " + fact}] * 4,
        "supersede": [{"content": "NONE"}] * 4,
        "quick": [{"content": "ok"}] * 4,
    })
    app.cfg.auto_memory = True

    async def go():
        await app.handle({"text": text, "message_id": 1, "chat_id": 555})
        await asyncio.sleep(0.6)
    run(asyncio.wait_for(go(), 30))
    rows = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    said = [b for k, b in app.tg.sent if k == "text"]
    srv.stop()
    return rows, said


def test_a_fact_withdrawn_in_the_same_message_is_not_stored(tmp_path):
    """The turn from the issue. This is the one that reds while the write is
    still there."""
    rows, said = _turn(tmp_path, WITHDRAWN)
    assert rows == [], rows
    # and the turn does not swap the wrong memory for the wrong sentence (#27)
    assert not any(NOT_KEPT in s for s in said), said


def test_a_statement_with_no_withdrawal_is_still_stored(tmp_path):
    """The skip is about the withdrawal, not about the words in it."""
    rows, said = _turn(tmp_path, STATEMENT)
    assert rows == ["his bike service is due on 3 Jan"], rows


def test_the_withdrawal_shape_needs_words_before_it():
    """Position is the whole test. A deictic forget with nothing before it is
    a topic change, and this shape must not claim it - what the anchored cue
    does with "forget it, ..." is its own, older decision and not this one."""
    assert not A._forget_withdraws(TOPIC_CHANGE)
    assert not A._forget_withdraws("forget it")
    assert not A._forget_withdraws("forget that")
    assert A._forget_withdraws(WITHDRAWN)
    assert A._forget_withdraws("the bike is booked for the 3rd. forget that")
    # "don't forget that ..." is a keep wearing the same words
    assert not A._forget_withdraws(
        "don't forget that my bike service is due on 3 Jan")


def test_the_two_shapes_of_a_forget():
    for text in ("forget that my bike service is due on 3 Jan",
                 "my bike service is due on 3 Jan, forget that",
                 "my bike service is due on 3 Jan - drop it",
                 "the bike is booked for the 3rd. forget that"):
        assert A._forget_instruction(text), text
    for text in ("forget it",
                 "don't forget that my bike service is due on 3 Jan",
                 "my bike service is due on 3 Jan"):
        assert not A._forget_instruction(text), text
