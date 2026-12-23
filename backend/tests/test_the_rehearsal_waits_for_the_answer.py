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
import json
import time

from stick import rehearsal, smoke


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
    path = tmp_path / "stick.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO kv(k, v) VALUES ('tg_last_poll', ?)",
                 (str(stamp),))
    conn.commit()
    conn.close()
    return str(tmp_path)


def _log(tmp_path, *lines):
    """A log.jsonl of the lines given: dicts are traced, strings are printed."""
    path = tmp_path / "agent-1.log"
    out = []
    for ln in lines:
        if isinstance(ln, dict):
            out.append(json.dumps(ln) + "\n")
        else:
            out.append(str(ln) + "\n")
    path.write_text("".join(out))
    return str(path)


def _turn(mid=41, lane="front", ts=None):
    return {"ts": time.time() if ts is None else ts, "event": "turn_path",
            "path": "chat", "lane": lane, "mid": mid}


def _end(mid=41, deferred=False):
    return {"event": "turn_end", "deferred": deferred, "mid": mid,
            "turn_ms": 10}


def test_a_stamp_that_moves_is_waited_for(tmp_path):
    """A wedged poller is not the only reason a stamp is late (12-20)."""
    d = _store_with_stamp(tmp_path, 100.0)
    log = _log(tmp_path, "stick up")

    def _move():
        import time as _t
        _t.sleep(1.5)
        conn = sqlite3.connect(str(tmp_path / "stick.db"), timeout=10)
        conn.execute("UPDATE kv SET v='120' WHERE k='tg_last_poll'")
        conn.commit()
        conn.close()

    threading.Thread(target=_move, daemon=True).start()
    stamp, busy = rehearsal._wait_stamp_or_turn(d, log, 100.0, seconds=20.0)
    assert stamp == 120.0 and busy is False


def test_no_stamp_and_no_turn_is_a_wedged_poller(tmp_path):
    """RED the way it should be red: nothing moves and nothing explains it."""
    d = _store_with_stamp(tmp_path, 100.0)
    log = _log(tmp_path, "stick up", _turn(), _end())
    stamp, busy = rehearsal._wait_stamp_or_turn(d, log, 100.0, seconds=1.5)
    assert stamp == 100.0 and busy is False
    assert not (stamp > 100.0 or busy)          # what the check asserts


def test_no_stamp_while_a_turn_is_open_is_not_a_wedged_poller(tmp_path):
    """GREEN with a turn longer than any window: the log says why it is quiet."""
    d = _store_with_stamp(tmp_path, 100.0)
    log = _log(tmp_path, "stick up", _turn(), _end(), _turn())
    stamp, busy = rehearsal._wait_stamp_or_turn(d, log, 100.0, seconds=1.5)
    assert stamp == 100.0 and busy is True
    assert (stamp > 100.0) or busy              # what the check asserts


def test_a_turn_that_closed_is_not_in_flight(tmp_path):
    assert rehearsal._turn_in_flight(
        _log(tmp_path, "stick up", _turn(), _end())) is False
    assert rehearsal._turn_in_flight(
        _log(tmp_path, "stick up", _end(), _turn())) is True
    assert rehearsal._turn_in_flight(str(tmp_path / "missing.log")) is False


def test_a_worker_lane_line_never_opens_a_turn(tmp_path):
    """delegate writes turn_path with lane "worker" and nothing closes it."""
    log = _log(tmp_path, "stick up", _turn(), _end(), _turn(lane="worker"))
    assert rehearsal._turn_in_flight(log) is False


def test_a_turn_past_its_cap_is_a_corpse_not_a_live_turn(tmp_path):
    """A killed process leaves its line open; a stuck turn must not excuse a
    quiet poller for ever (12-20, review)."""
    old = time.time() - (rehearsal.TURN_CAP_S + 5)
    log = _log(tmp_path, "stick up", _turn(ts=old))
    assert rehearsal._turn_in_flight(log) is False
    fresh = _log(tmp_path, "stick up", _turn(ts=time.time() - 5))
    assert rehearsal._turn_in_flight(fresh) is True


def test_a_boot_after_the_line_clears_it(tmp_path):
    log = _log(tmp_path, _turn(), "stick up")
    assert rehearsal._turn_in_flight(log) is False


def test_one_turns_end_does_not_close_anothers_turn(tmp_path):
    """A's delegated task finishing while B runs must not say "no turn".

    Measured shape (12-20, review): A opens (mid 41, delegated), B opens
    (mid 42, running), A's deferred end arrives - and a single slot says no
    turn while B is still running, so a working poller fails the quiet check.
    """
    log = _log(tmp_path, "stick up", _turn(mid=41), _turn(mid=42),
               _end(mid=41, deferred=True))
    assert rehearsal._turn_in_flight(log) is True
    log2 = _log(tmp_path, "stick up", _turn(mid=41), _turn(mid=42),
                _end(mid=42), _end(mid=41, deferred=True))
    assert rehearsal._turn_in_flight(log2) is False


def test_a_turn_stamped_in_the_future_is_not_live_for_ever(tmp_path):
    """A clock that steps back must not make one line live for skew + cap."""
    future = time.time() + rehearsal.TURN_CAP_S + 60
    assert rehearsal._turn_in_flight(_log(tmp_path, "stick up", _turn(ts=future))) is False
    near = time.time() + 1
    assert rehearsal._turn_in_flight(_log(tmp_path, "stick up", _turn(ts=near))) is True


def test_the_turn_cap_is_the_products_own_rule():
    """Pinned to front_timeout + REAPER_GRACE_S so the two cannot drift."""
    import dataclasses
    from stick.agent import Stick
    from stick.config import Config
    default = {f.name: f.default for f in dataclasses.fields(Config)}
    assert rehearsal.TURN_CAP_S == float(default["front_timeout"]) \
        + Stick.REAPER_GRACE_S


def test_the_digest_is_pinned_for_the_run(tmp_path):
    """The weekday stops deciding the rehearsal's result (12-20)."""
    from stick import usage
    d = _store_with_stamp(tmp_path, 100.0)
    assert rehearsal._pin_weekly_digest(d) is True
    conn = sqlite3.connect(str(tmp_path / "stick.db"))
    got = conn.execute("SELECT v FROM kv WHERE k='weekly_digest'").fetchone()
    conn.close()
    assert got is not None and got[0] == str(usage.today()), got


def test_pinning_needs_a_store_to_pin(tmp_path):
    assert rehearsal._pin_weekly_digest(str(tmp_path)) is False


# --------------------------------------- against a log the app itself wrote
def test_the_apps_own_log_says_no_turn_after_a_plain_answer(tmp_path):
    """A PARSER TESTED ON FIXTURES IS TESTED ON ITS AUTHOR'S ASSUMPTIONS.

    The first version of _turn_in_flight was green on logs written by hand and
    wrong on the app's own: _mark writes turn_path and the turn's finally wrote
    turn_end BEFORE it, so an ordinary answer's last two lines were its end and
    then its start, and the opening lived to the cap (12-20, review). This
    reads the log the app writes.
    """
    import os
    from test_core import make_app, run
    app, srv = make_app(tmp_path, [{"content": "hello"}])
    try:
        run(app.handle({"text": "hi", "message_id": 1}))
    finally:
        srv.stop()
    log = os.path.join(str(app.cfg.data_dir), "log.jsonl")
    assert rehearsal._turn_in_flight(log) is False


def test_a_button_tap_does_not_leave_a_turn_open(tmp_path):
    """A callback reaches the backstop turn_end, which carried no id."""
    import os
    from test_core import make_app, run
    app, srv = make_app(tmp_path, [{"content": "hello"}])
    try:
        run(app.handle({"text": "hi", "message_id": 1}))
        run(app.handle({"text": "", "message_id": 2, "callback_id": "c1",
                        "callback_data": "noop"}))
    finally:
        srv.stop()
    log = os.path.join(str(app.cfg.data_dir), "log.jsonl")
    assert rehearsal._turn_in_flight(log) is False
