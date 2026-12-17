"""Two composed delivery lines, counted rather than trusted.

The ambiguous-artifact failure line and the empty-delivery line both compose a
sentence, send it, react, and then mark the task delivered - and neither was
measured on the count. A store that says delivered while nothing went out, or
while two things went out, is the defect this family keeps producing, so each
site is pinned three ways: the line went out, the store reads back delivered,
and exactly ONE line went out.

The count is the point. It is the assertion that would have caught the boot
notice retrying five times, and it is the one a "did it send" check cannot make.
"""
import asyncio

from test_core import make_app


def _capture(app):
    sent = []

    async def send(t, reply_to=None, buttons=None):
        sent.append(str(t))
        return len(sent)

    app.tg.send = send
    return sent


def test_the_ambiguous_artifact_line_speaks_once_and_closes_the_task(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    sent = _capture(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "two copies",
             "files": [], "ambiguous_artifact": "report.pdf"}), 30))
        # 1. the line went out
        assert sent, "nothing was said"
        assert any("report.pdf" in t for t in sent), sent
        # 2. the store holds the task delivered, read back from the store
        assert app.store.task_get(tid)["delivered"], (
            "the store does not hold the task as delivered")
        # 3. exactly one line
        assert len(sent) == 1, sent
    finally:
        srv.stop()


def test_the_empty_delivery_line_speaks_once_and_closes_the_task(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Ping phone", "ping the phone")
    app.store.task_finish(tid, "done", "done.", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")   # the bounce already ran
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    sent = _capture(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "done.", "files": []}), 30))
        # 1. the line went out
        assert sent, "nothing was said"
        assert any("Couldn't finish" in t for t in sent), sent
        assert "empty_delivery_told" in seen, seen[-8:]
        # 2. the store holds the task delivered, read back from the store
        assert app.store.task_get(tid)["delivered"], (
            "the store does not hold the task as delivered")
        # 3. exactly one line
        assert len(sent) == 1, sent
    finally:
        srv.stop()
