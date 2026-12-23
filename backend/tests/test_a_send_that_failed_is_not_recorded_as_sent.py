"""A trace that says a line was sent, or a row that says a task was delivered,
is a claim about the wire - and none of these five sites checked the wire.

Each of the five writes something after a bare call to _say: an assistant row,
task_mark_delivered, an empty_delivery_told trace, secret_link_sent, brief_sent.
The question was never "did the send succeed" but whether the write should
happen at all, and for four of them the answer was that it must happen only when
the line went.

Every site here is driven both ways. One half alone cannot tell "follows the
send" from "never writes": a trace that is always not_told passes a test that
only looks at the refused case.
"""
import asyncio

from test_core import make_app


def _traced(app):
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    return seen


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


def test_a_refused_brief_does_not_spend_the_day(tmp_path, monkeypatch):
    """THE DAY IS SPENT WHEN THE BRIEF ARRIVED (12-17). brief_last was stamped
    before the send, so a refused brief was never retried that day and the
    trace still said brief_sent."""
    from stick import brief as _brief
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


def test_a_refused_failure_line_does_not_close_the_task(tmp_path):
    """THE DELIVERY ITSELF (12-17). task_mark_delivered ran either way, so a
    refused failure line closed the task: the record said he had been told
    what went wrong, and the silence sweep had no task to speak for."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    _refuse(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": []}), 30))
        assert not app.store.task_get(tid)["delivered"], (
            "the task was closed with nothing on the wire")
    finally:
        srv.stop()


def test_a_failure_line_that_went_does_close_the_task(tmp_path):
    """The other half: when the failure line does go, the task is delivered.
    Without this, a guard that never marks delivered at all passes the test
    above and the silence sweep speaks for a task he has already been told
    about."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": []}), 30))
        assert app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def test_a_refused_empty_delivery_is_not_traced_as_told(tmp_path):
    """The empty-delivery line (12-17): the trace said empty_delivery_told and
    the task was marked delivered whether or not the line went."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Ping phone", "ping the phone")
    app.store.task_finish(tid, "done", "done.", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")   # the bounce already ran
    seen = _traced(app)
    _refuse(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "done.", "files": []}), 30))
        assert "empty_delivery_not_told" in seen, seen[-8:]
        assert "empty_delivery_told" not in seen, seen[-8:]
        assert not app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def test_an_empty_delivery_that_went_is_traced_as_told(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Ping phone", "ping the phone")
    app.store.task_finish(tid, "done", "done.", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")
    seen = _traced(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "done.", "files": []}), 30))
        assert "empty_delivery_told" in seen, seen[-8:]
        assert "empty_delivery_not_told" not in seen, seen[-8:]
        assert app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def _consent(app):
    from stick import consent
    app.cfg.public_base_url = "https://solus.test"
    consent.configure(app.cfg.data_dir, "https://solus.test", 900)


def test_a_refused_secret_link_is_not_traced_as_sent(tmp_path):
    """The link is the one thing he needs to answer a secret request, so a
    trace that says it was sent when the send was refused leaves the record
    claiming a gate he never saw (12-17)."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _consent(app)
    seen = _traced(app)
    _refuse(app)
    try:
        link = asyncio.run(asyncio.wait_for(
            app.request_secret_link("SHOP_PW", ["shop.example"], "to buy"),
            30))
        assert "https://solus.test/s/" in link, link
        assert "secret_link_not_sent" in seen, seen[-8:]
        assert "secret_link_sent" not in seen, seen[-8:]
    finally:
        srv.stop()


def test_a_secret_link_that_went_is_traced_as_sent(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _consent(app)
    seen = _traced(app)
    try:
        asyncio.run(asyncio.wait_for(
            app.request_secret_link("SHOP_PW", ["shop.example"], "to buy"), 30))
        assert "secret_link_sent" in seen, seen[-8:]
        assert "secret_link_not_sent" not in seen, seen[-8:]
    finally:
        srv.stop()
