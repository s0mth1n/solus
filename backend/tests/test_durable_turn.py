"""An ask survives the box.

The row: a message he sends while the process is working lived in memory. If
the box restarted mid-turn, the ask was gone and he was left believing it was
being handled - the same class as the delivery sweep that never delivered.

What is pinned here, all through the real front door (app.handle), with the
process killed between stages by making the stage raise and then booting a
second app over the same data directory:

- his message is written down before any work starts on it, with its chat
  and time;
- a restart mid-turn says plainly that it stopped and offers a retry;
- a turn that was already answered is never answered twice;
- a worker that died with the box is reported, not orphaned.
"""
import asyncio

import pytest

from test_core import make_app, run, _texts


def _app(tmp_path, script=None):
    return make_app(tmp_path, script or {
        "front": [{"content": "ok"}] * 6,
        "memory": [{"content": "NOTHING"}] * 6,
        "quick": [{"content": "ok"}] * 4})


def _send(app, text, mid=1, **item):
    async def go():
        try:
            await app.handle({"text": text, "message_id": mid, **item})
        except BaseException:
            pass            # the kill: the stage under test raised
        await asyncio.sleep(0.25)

    run(go())


def _turns(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT id, msg_id, chat, text, ts, stage FROM turns ORDER BY id"
    ).fetchall()]


def test_the_ask_is_written_down_before_any_work_starts(tmp_path):
    app, srv = _app(tmp_path)
    seen = {}

    async def peek(*a, **k):
        seen["rows"] = _turns(app)

    app._front_turn = peek
    _send(app, "call the plumber tomorrow", mid=7, chat_id=555)
    srv.stop()
    assert seen["rows"], "no turn row existed when the turn started"
    row = seen["rows"][0]
    assert row["text"] == "call the plumber tomorrow", row
    assert row["chat"] == "tg:555", row
    assert row["ts"], row
    assert row["stage"] == "running", row


def test_a_kill_mid_turn_is_reported_after_a_restart(tmp_path):
    app, srv = _app(tmp_path)

    async def die(*a, **k):
        # a process that dies mid-turn: no reply, no fallback line, just
        # the row left open where the next boot can find it
        raise KeyboardInterrupt("the box went down")

    app._front_turn = die
    _send(app, "hello there", mid=8, chat_id=555)
    srv.stop()
    assert [r["stage"] for r in _turns(app)] == ["running"], _turns(app)
    # the process comes back over the same data
    app2, srv2 = _app(tmp_path)
    run(app2._boot_recovery())
    srv2.stop()
    sent = " ".join(_texts(app2))
    assert "hello there" in sent, sent
    assert "did not finish" in sent, sent
    assert "retry" in sent, sent
    assert [r["stage"] for r in _turns(app2)] == ["interrupted"], _turns(app2)


def test_the_interrupted_line_claims_nothing_was_done(tmp_path):
    """The notice names the ask and offers a retry - and claims no action.

    Measured on the box 2026-12-17: a reminder ask was cut by a restart and the
    product said "I restarted while I was working on ... It did not finish. Say
    retry and I'll run it again." while the reminders table stayed empty. The
    line is right; what this pins is that it never also says the thing was set,
    booked or sent. No timing is involved: the kill is a raising stage and the
    boot is a second app over the same data, so turns getting faster or slower
    cannot change the result.
    """
    app, srv = _app(tmp_path)

    async def die(*a, **k):
        raise KeyboardInterrupt("the box went down")

    app._front_turn = die
    _send(app, "remind me to check the box in 3 minutes", mid=11, chat_id=555)
    srv.stop()
    app2, srv2 = _app(tmp_path)
    run(app2._boot_recovery())
    srv2.stop()
    sent = " ".join(_texts(app2))
    assert "remind me to check the box in 3 minutes" in sent, sent
    assert "did not finish" in sent, sent
    assert "retry" in sent, sent
    low = sent.lower()
    for claim in ("reminder set", "i've set", "i have set", "scheduled",
                  "booked", "sent it", "done."):
        assert claim not in low, (claim, sent)
    assert [r["stage"] for r in _turns(app2)] == ["interrupted"], _turns(app2)


def test_an_answered_turn_is_never_answered_twice_after_a_restart(tmp_path):
    app, srv = _app(tmp_path, {"front": [{"content": "Booked."}] * 6,
                               "memory": [{"content": "NOTHING"}] * 6,
                               "quick": [{"content": "ok"}] * 4})
    _send(app, "book the blue door for two", mid=9, chat_id=555)
    srv.stop()
    assert [r["stage"] for r in _turns(app)] == ["answered"], _turns(app)
    app2, srv2 = _app(tmp_path)
    run(app2._boot_recovery())
    # the finished turn is closed quietly: no "I restarted while I was
    # working on ..." for a message he already has an answer to
    assert not _texts(app2), _texts(app2)
    assert [r["stage"] for r in _turns(app2)] == ["answered"], _turns(app2)
    # and a replay of the same message is not answered a second time
    _send(app2, "book the blue door for two", mid=9, chat_id=555)
    srv2.stop()
    assert not _texts(app2), _texts(app2)


def test_a_worker_that_died_with_the_box_is_reported_not_orphaned(tmp_path):
    app, srv = _app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task", {
            "title": "goa trip plan", "brief": "plan the goa trip"})]},
                  {"content": ""}],
        "memory": [{"content": "NOTHING"}] * 6,
        "worker": [{"content": "done"}]})

    async def never(*a, **k):
        # the box went down before the worker wrote anything: the task row
        # is left running with nothing stepping it, which is exactly the
        # state a kill leaves behind
        return None

    app._worker_run = never
    _send(app, "plan the goa trip", mid=11, chat_id=555)
    srv.stop()
    rows = [dict(r) for r in app.store.db.execute(
        "SELECT title, status FROM tasks")]
    assert rows and rows[0]["status"] == "running", rows
    app2, srv2 = _app(tmp_path)
    run(app2._boot_recovery())
    srv2.stop()
    sent = " ".join(_texts(app2))
    assert "goa trip" in sent.lower(), sent

def test_a_reply_that_never_went_out_leaves_the_turn_open(tmp_path):
    """The close has to read the SEND, not the attempt.

    The gate mutated `if _went and ...` to `if ...` and all four tests still
    passed, which meant a reply the transport refused closed the turn as
    answered: the boot sweep only looks at rows still running, so the ask was
    lost in exactly the way this branch exists to prevent. Here the send
    returns False, the row must stay running, and the next boot must report it
    (main 12-16)."""
    app, srv = _app(tmp_path, {"front": [{"content": "Booked."}] * 6,
                               "memory": [{"content": "NOTHING"}] * 6,
                               "quick": [{"content": "ok"}] * 4})

    async def refused(*a, **k):
        return False            # the transport took it and delivered nothing

    app.tg.send = refused
    # a plain ask, answered by the front itself: the delegate lane has its own
    # delivery path, and this test is about the front turn's close
    _send(app, "hello there", mid=12, chat_id=555)
    srv.stop()
    assert [r["stage"] for r in _turns(app)] == ["running"], _turns(app)
    app2, srv2 = _app(tmp_path)
    run(app2._boot_recovery())
    srv2.stop()
    sent = " ".join(_texts(app2))
    assert "did not finish" in sent, sent
    assert "retry" in sent, sent
    assert [r["stage"] for r in _turns(app2)] == ["interrupted"], _turns(app2)


def test_a_row_caught_mid_send_is_closed_and_he_is_told(tmp_path):
    """The other window: the process dies between the send and the close, so
    the row is left in 'sending'.

    This was first written against turn_answered, which counted any assistant
    message after the row opened - it could not tell a reply from an
    acknowledgement written in the same turn. The stage the funnel writes is
    the fact instead: 'sending' means the transport was called, so the reply
    may have arrived.

    RE-BASELINED 12-18. This asserted that the sweep says nothing, which was
    the rule before 0d339f5f ("a reply that may be gone is said, not
    assumed"): the row is still closed as answered - a reply that did arrive
    is never announced as unfinished - but he is told the one thing that is
    true either way, because silence leaves him believing a reply that may be
    gone is still coming. The sentence hedges on the record ("nothing in the
    record says it arrived"), never on what happened, so it does not tell him
    the reply failed.
    """
    app, srv = _app(tmp_path, {"front": [], "worker": []})
    tid = app.store.turn_begin("tg:555", "book the blue door for two", 13)
    app.store.turn_close(tid, "sending")     # died with the send in flight
    srv.stop()
    app2, srv2 = _app(tmp_path)
    run(app2._boot_recovery())
    srv2.stop()
    texts = _texts(app2)
    assert len(texts) == 1, texts
    line = texts[0]
    assert "book the blue door for two" in line, line
    assert "nothing in the record says it arrived" in line, line
    assert "say retry" in line, line
    # the row is closed, not left in flight, and never reopened as a reply
    assert [r["stage"] for r in _turns(app2)] == ["answered"], _turns(app2)
