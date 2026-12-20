"""The rehearsal's wait reads the answer, not the first message after the mark.

WHAT HAPPENED (12-20). `test_the_whole_deploy_runs_on_a_box_that_has_never_had_it`
was red on main with:

    FAIL  a message pushed while a poll was hanging still gets an answer
          (11s, Weekly spend: 2 calls, 2 tokens in, 2 out, $0.00 this week ...)

and the line is not a wrong answer - it is a different message. `_wait_reply`
returned the first message that arrived after the mark, and a freshly booted
app's nightly catch-up sends the weekly spend digest on a Sunday. The answer to
the pushed message came later: it has to wait out the hung poll's own read
timeout. Reproduced on a plain box with no digest in the picture at all, the
same answer arrived 50.2s after the push while the poll hung, so the app does
answer; the wait had stopped looking.

These cases pin the two halves: a message that is not the answer is not
returned, and a wait that never sees the answer still says so - and says what
it saw instead, so a wrong answer and a late one read differently.
"""
import time

from solus import rehearsal, smoke


class _Tg:
    """The two attributes _wait_reply touches: the sent list and its lock."""

    def __init__(self, texts):
        import threading
        self.sent = [(smoke.OWNER_ID, t) for t in texts]
        self._lock = threading.Lock()
        self.wait_note = ""


class _Proc:
    returncode = None

    def poll(self):
        return None


def _wait(tg, seconds=0.6, **kw):
    return rehearsal._wait_reply(tg, _Proc(), deadline=time.time() + seconds,
                                 **kw)


def test_a_digest_that_arrives_first_is_not_the_answer():
    tg = _Tg(["Weekly spend: 2 calls, 2 tokens in, 2 out, $0.00 this week",
              smoke.REPLY])
    assert _wait(tg, expect=smoke.REPLY) == smoke.REPLY


def test_without_an_expectation_the_first_message_is_still_returned():
    """The callers that only ask "did anything come back" keep their reading."""
    digest = "Weekly spend: 2 calls, 2 tokens in, 2 out, $0.00 this week"
    tg = _Tg([digest, smoke.REPLY])
    assert _wait(tg) == digest


def test_an_answer_that_never_comes_is_none_and_names_what_did():
    digest = "Weekly spend: 2 calls, 2 tokens in, 2 out, $0.00 this week"
    tg = _Tg([digest])
    assert _wait(tg, seconds=0.4, what="an answer to 'still there?'",
                 expect=smoke.REPLY) is None
    assert "no an answer to 'still there?'" in tg.wait_note, tg.wait_note
    assert "Weekly spend" in tg.wait_note, tg.wait_note


def test_nothing_at_all_says_so_without_inventing_a_message():
    tg = _Tg([])
    assert _wait(tg, seconds=0.3, what="an answer", expect=smoke.REPLY) is None
    assert "it sent instead" not in tg.wait_note, tg.wait_note
