"""The _deliver_inner pass: every write follows the send it claims.

DELIVER_INNER_MAP.md at the repo root maps this function. The defect class is
one shape repeated through it: a row, a trace or a delivered mark written as if
a line landed, whether or not the send went. A refused send then leaves a record
saying he was told, and a task closed with nothing on the wire - which also
disarms the delivery sweep, because it only retries rows that are still open.

A DELIVERY-PATH TEST MUST REFUSE EVERY WAY A LINE CAN LEAVE. Refusing only
tg.send does not drive the path at all: an answer with no files is sent as a
document built from it, so a test that refuses send alone stays green on a path
it never blocked. This harness refuses send, send_document, send_photo,
send_voice and send_album.

Each test is paired with the one that must stay green: a fix that stops the
record on a refused send must not stop it on a delivered one.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_core import make_app


def _traced(app):
    """Every trace event with its fields, so a test can ask which step
    happened rather than which name appeared: the delivery's steps all share
    the event name deliver_step."""
    seen = []
    orig = app.trace

    def both(event, **fields):
        seen.append((event, fields))
        return orig(event, **fields)
    app.trace = both
    return seen


def _steps(seen):
    return [f.get("step") for e, f in seen if e == "deliver_step"]


def _refuse(app):
    """Refuse every way a line or a file can leave."""
    async def refuse(*a, **k):
        return None
    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, refuse)


def _assistant_rows(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


ANSWER = "The cheapest fare was 8,400 rupees."


def _run(app, tid, text=ANSWER, ok=True, files=None):
    asyncio.run(asyncio.wait_for(app._deliver(
        {"task_id": tid, "ok": ok, "text": text, "files": files or []}), 30))


def test_a_refused_answer_is_not_marked_delivered(tmp_path):
    """The ordinary path: an answer with no files. Refuse every send and the
    task used to close anyway, so the sweep had nothing left to retry and the
    one thing he never heard was that nothing arrived."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    _refuse(app)
    try:
        _run(app, tid)
        assert not app.store.task_get(tid)["delivered"], (
            "the task was closed with nothing on the wire")
        rows = _assistant_rows(app)
        assert not any("8,400" in r for r in rows), rows
    finally:
        srv.stop()


def test_a_refused_answer_is_traced_as_not_marked(tmp_path):
    """The log has to say which happened: marked, held, or not marked."""
    app, srv = make_app(tmp_path, [])
    seen = _traced(app)
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    _refuse(app)
    try:
        _run(app, tid)
        assert "not_marked" in _steps(seen), _steps(seen)
    finally:
        srv.stop()


def test_a_refused_answer_does_not_get_a_done_mark(tmp_path):
    """He reads the reaction before the text. A done mark on a turn where
    nothing left says delivered for a line that never went."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    _refuse(app)
    try:
        _run(app, tid)
        assert app.tg.reacts == [], app.tg.reacts
    finally:
        srv.stop()


def test_an_answer_that_landed_is_recorded_once_and_closes_the_task(tmp_path):
    """The other half: with the send working, the row is written and the task
    closes. A fix that keeps the row off a refused send must not keep it off a
    delivered one."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    try:
        _run(app, tid)
        assert app.store.task_get(tid)["delivered"]
        rows = _assistant_rows(app)
        assert sum("8,400" in r for r in rows) == 1, rows
        assert (3, "\U0001f4af") in app.tg.reacts, app.tg.reacts
    finally:
        srv.stop()
