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


# ---------------------------------------------------------------- the stamp
import sqlite3
import threading


def _store_with_stamp(tmp_path, stamp):
    path = tmp_path / "solus.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO kv(k, v) VALUES ('tg_last_poll', ?)",
                 (str(stamp),))
    conn.commit()
    conn.close()
    return str(tmp_path)


def test_a_stamp_that_moves_is_waited_for_rather_than_slept_past(tmp_path):
    """30s of sleep was shorter than the 51s a hung read costs (12-20)."""
    d = _store_with_stamp(tmp_path, 100.0)

    def _move():
        import time as _t
        _t.sleep(1.5)
        conn = sqlite3.connect(str(tmp_path / "solus.db"), timeout=10)
        conn.execute("UPDATE kv SET v='120' WHERE k='tg_last_poll'")
        conn.commit()
        conn.close()

    threading.Thread(target=_move, daemon=True).start()
    assert rehearsal._wait_new_stamp(d, 100.0, seconds=20.0) == 120.0


def test_a_stamp_that_never_moves_still_fails_the_check(tmp_path):
    d = _store_with_stamp(tmp_path, 100.0)
    got = rehearsal._wait_new_stamp(d, 100.0, seconds=1.5)
    assert got == 100.0, got
    assert not (got and got > 100.0)          # what the check asserts


def test_the_digest_is_pinned_for_the_run(tmp_path):
    """The weekday stops deciding the rehearsal's result (12-20)."""
    from solus import usage
    d = _store_with_stamp(tmp_path, 100.0)
    assert rehearsal._pin_weekly_digest(d) is True
    conn = sqlite3.connect(str(tmp_path / "solus.db"))
    got = conn.execute("SELECT v FROM kv WHERE k='weekly_digest'").fetchone()
    conn.close()
    assert got is not None and got[0] == str(usage.today()), got


def test_pinning_needs_a_store_to_pin(tmp_path):
    assert rehearsal._pin_weekly_digest(str(tmp_path)) is False
