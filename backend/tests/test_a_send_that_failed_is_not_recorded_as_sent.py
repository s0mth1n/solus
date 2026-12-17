"""A trace that says a line was sent, or a row that says a task was delivered,
is a claim about the wire - and none of these five sites checked the wire.

Each of the five writes something after a bare call to _say: an assistant row,
task_mark_delivered, an empty_delivery_told trace, secret_link_sent, brief_sent.
The question was never "did the send succeed" but whether the write should
happen at all, and for four of them the answer was that it must happen only when
the line went.
"""
import asyncio

from test_core import make_app


def _traced(app):
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    return seen


def test_a_refused_brief_does_not_spend_the_day(tmp_path, monkeypatch):
    """THE DAY IS SPENT WHEN THE BRIEF ARRIVED (12-17). brief_last was stamped
    before the send, so a refused brief was never retried that day and the
    trace still said brief_sent."""
    from solus import brief as _brief
    app, srv = make_app(tmp_path, {})
    seen = _traced(app)
    monkeypatch.setattr(_brief, "build", lambda _app, _now=None: "the brief")

    async def refuse(t, *a, **k):
        return None

    app.tg.send = refuse
    try:
        out = asyncio.run(asyncio.wait_for(app._send_brief(), 30))
        assert out is False, out
        assert app.store.kv_get("brief_last", "") == "", (
            "the day was spent on a brief that never arrived")
        assert "brief_not_sent" in seen, seen[-8:]
        assert "brief_sent" not in seen, seen[-8:]
    finally:
        srv.stop()


def _refuse(app):
    """Refuse every way a line or a file can leave. A delivery can go out as a
    document built from the answer, so refusing only send() would leave the
    test green on a path it never blocked."""
    async def refuse(t, *a, **k):
        return None
    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, refuse)


def _assistant_rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def _refuse(app):
    """Refuse every way a line or a file can leave. A delivery can go out as a
    document built from the answer, so refusing only send() would leave a test
    green on a path it never blocked."""
    async def refuse(t, *a, **k):
        return None
    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, refuse)


def _assistant_rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def test_a_refused_ambiguous_line_does_not_close_the_task(tmp_path):
    """The ambiguous-artifact line was written as an assistant row here and the
    task marked delivered, both after a bare call to _say. The funnel already
    writes the row for a line that goes, so the second writer only ever added
    the case where nothing went."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    _refuse(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "two copies",
             "files": [], "ambiguous_artifact": "report.pdf"}), 30))
        assert not app.store.task_get(tid)["delivered"]
        assert not any("report.pdf" in (c or "") for c in _assistant_rows(app)), \
            _assistant_rows(app)
    finally:
        srv.stop()
