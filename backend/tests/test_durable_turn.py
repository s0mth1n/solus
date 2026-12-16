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
