"""Two delivery routes that could still leave a task open on an app-only host.

The nine-site pass made every caller ask whether the send landed, and gate 6
found that two of those sites were readings rather than pins: reverting the
check on the ambiguous-artifact line (~9198) or the empty-delivery line (~9588)
left every test green, including the ones that look like they cover it, because
they all drive a transport that refuses. An app-only host does not refuse - it
answers 0 with no id - so the two routes that close a task after a line went out
were never measured in the shape that was broken.
"""
import asyncio

from test_core import make_app
from solus.telegram import NullTG


def _traced(app):
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    return seen


def test_an_ambiguous_artifact_line_the_app_took_closes_the_task(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    app.tg = NullTG()
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "two copies",
             "files": [], "ambiguous_artifact": "report.pdf"}), 30))
        assert app.store.task_get(tid)["delivered"], (
            "the app took the line and the task was left open")
    finally:
        srv.stop()


def test_an_empty_delivery_line_the_app_took_closes_the_task(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Ping phone", "ping the phone")
    app.store.task_finish(tid, "done", "done.", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")   # the bounce already ran
    app.tg = NullTG()
    seen = _traced(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": True, "text": "done.", "files": []}), 30))
        assert "empty_delivery_told" in seen, seen[-8:]
        assert app.store.task_get(tid)["delivered"], (
            "the app took the line and the task was left open")
    finally:
        srv.stop()
