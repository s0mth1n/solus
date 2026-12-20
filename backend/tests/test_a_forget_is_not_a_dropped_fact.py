"""A forget is not a fact he stated and we dropped (#27, 12-19).

THE TURN, measured on aa87d2c0: he says "forget that my bike service is due
on 3 Jan" and the chat gets two lines that contradict each other about one
turn -

  I did not keep what you told me about "forget that my bike service is due
  on...". Say it again and I will.
  There was nothing in memory on that to delete.

The second is the delete answering. The first is the stated-not-stored check,
which reads every date and number in his words as a value he gave us: a
forget instruction carries the very date it asks to remove, so the check
reported a loss for the thing he had just asked to drop. That is false on its
own terms - a forget contains no fact for the app to have kept - and in
answer to a forget it reads as "your message was lost, say it again", which
is the one thing he would act on.

WHAT DECIDES IT: the same `_FORGET_CUE` the product already acts on when it
does the forgetting. Two writers over one turn, and the one that speaks now
cannot disagree with the one that acts.

WHAT THESE TESTS PIN: the sentence he receives on a forget, the sentence he
still receives when a stated value really did not land, and the cue itself.
"""
import asyncio

from test_core import make_app, run
from solus import agent as A

BIKE = "forget that my bike service is due on 3 Jan"
STATEMENT = "my bike service is due on 3 Jan"
NOT_KEPT = "did not keep what you told me"


def _app(tmp_path):
    return make_app(tmp_path, {
        "front": [{"content": "ok"}],
        "memory": [{"content": "NOTHING"}] * 4,
        "supersede": [{"content": "NONE"}] * 4,
        "quick": [{"content": "ok"}] * 4,
    })


def _drive(tmp_path, text):
    """One turn, with the gap check made to report a missing value.

    The check itself is not what these tests are about, and on this fake the
    extractor's own fallback stores his words verbatim, so the value would
    always read as held and the line would never be said either way. What is
    under test is WHO gets to decide: the store answers "3 jan is missing" and
    records whether it was asked at all.
    """
    app, srv = _app(tmp_path)
    app.cfg.auto_memory = True
    asked = []

    def _gap(t, msg_id=None):
        asked.append(t)
        return {"stated": ["3 jan"], "missing": ["3 jan"]}

    app.store.stated_not_stored = _gap

    async def go():
        await app.handle({"text": text, "message_id": 1, "chat_id": 555})
        await asyncio.sleep(0.5)
    run(asyncio.wait_for(go(), 30))
    said = [b for k, b in app.tg.sent if k == "text"]
    srv.stop()
    return said, asked


def test_a_forget_never_reaches_the_check_that_says_it_was_not_kept(tmp_path):
    """The turn in the issue. The check is not asked at all, so it cannot
    answer "I did not keep what you told me about ..." beside a delete that
    has just said there was nothing there to delete."""
    said, asked = _drive(tmp_path, BIKE)
    assert asked == [], asked
    assert not any(NOT_KEPT in s for s in said), said


def test_a_statement_still_reaches_it_and_still_says_so(tmp_path):
    """The check is not deleted: the same value stated as a fact is still
    asked about, and he is still told it did not land."""
    said, asked = _drive(tmp_path, STATEMENT)
    assert asked == [STATEMENT], asked
    assert any(NOT_KEPT in s for s in said), said


def test_the_cue_that_silences_it_is_the_one_that_forgets():
    """One definition: the route that does the forgetting and the check that
    stays quiet both read `_FORGET_CUE`, so they cannot drift apart."""
    for text in ("forget that my bike service is due on 3 Jan",
                 "forget my bike service is due on 3 Jan",
                 "delete the dentist note",
                 "erase the note about the boiler",
                 "please forget the boiler service date"):
        assert A._forget_instruction(text), text
    for text in ("forget it", "forget that", "forget this",
                 "don't forget the milk", "never forget her birthday",
                 "my bike service is due on 3 Jan"):
        assert not A._forget_instruction(text), text
