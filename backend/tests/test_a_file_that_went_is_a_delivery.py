"""A file that reached him is a delivery, whatever the line beside it did.

The partial-files arm of _deliver_inner sends twice: a line about what stopped,
then the files themselves. 51252625 gave that arm a `_went` so the task could
not be closed with nothing on the wire, but it captured the text send only. A
refused line beside a file that did arrive left `_went` false, so the task
stayed open and the silence sweep could speak for a run he had already been
handed - the same defect one branch over.

The two pins at the top are the crash that capture replaced: the arm sent
without ever assigning `_went`, so a failing delivery with files in the registry
raised UnboundLocalError at the delivered check and said nothing at all. They
are green on main because 51252625 landed the capture; nothing in the suite
drove the shape, which is why both defects got through a green gate.
"""
import asyncio
import os

from test_core import make_app


def _refuse(app):
    """The line never lands and no file leaves. A file the API refuses raises
    (Telegram.send_document says so in its own docstring), which is the shape
    that must not be counted as sent."""
    async def refuse(t, *a, **k):
        return None

    async def refuse_file(*a, **k):
        raise RuntimeError("sendDocument refused")

    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, refuse_file)


def _refuse_text_only(app):
    """The line never lands; every way a file can leave still works."""
    async def refuse(t, *a, **k):
        return None

    app.tg.send = refuse


def _task_with_a_file(app, tmp_path):
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    scr = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(scr, exist_ok=True)
    p = os.path.join(scr, "notes.txt")
    with open(p, "w") as fh:
        fh.write("hello")
    app.store.task_finish(tid, "done", "", [p])
    return tid, p


def _files_sent(app):
    return [b for k, b in app.tg.sent if k in ("doc", "photo")]


def test_a_failing_delivery_with_a_file_does_not_raise(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid, p = _task_with_a_file(app, tmp_path)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": [p]}), 30))
        assert app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def test_a_refused_line_beside_a_file_that_went_is_a_delivery(tmp_path):
    """THE GAP 51252625 LEFT (12-17). The text is refused and the file is not,
    so he was handed the file: the task is delivered and the silence sweep has
    nothing to speak for."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid, p = _task_with_a_file(app, tmp_path)
    _refuse_text_only(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": [p]}), 30))
        assert _files_sent(app), app.tg.sent
        assert app.store.task_get(tid)["delivered"], (
            "the file reached him and the task was left open for the sweep")
    finally:
        srv.stop()


def test_a_refused_line_and_a_refused_file_leave_the_task_open(tmp_path):
    """The other half: when neither went, delivered stays false, so the sweep
    still has the task to speak for."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid, p = _task_with_a_file(app, tmp_path)
    _refuse(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": [p]}), 30))
        assert not _files_sent(app), app.tg.sent
        assert not app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def _queue_files(app):
    """The transport's other answer: it did not take the file and queued it for
    retry, which send_document reports as False (Telegram.send_document: "False
    means there was no chat to send to"). Queued is not gone."""
    async def refuse(t, *a, **k):
        return None

    async def queued(*a, **k):
        return False

    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, queued)


def test_a_queued_file_beside_a_refused_line_keeps_the_task_open(tmp_path):
    """A FALSE FROM THE FILE SEND IS NOT A DELIVERY (12-17). The transport says
    it did not take the file and queued it, so nothing is on the wire: counting
    that file in `sent_files` would tell the task it is done while he has
    neither the line nor the file."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid, p = _task_with_a_file(app, tmp_path)
    _queue_files(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": [p]}), 30))
        assert not _files_sent(app), app.tg.sent
        assert not app.store.task_get(tid)["delivered"], (
            "a queued file was counted as a delivery")
    finally:
        srv.stop()


def _refuse_quietly(app):
    """The falsy shape gate 3 reproduced (12-17): every sender answers None -
    nothing on the wire, no exception, no False. The task came back delivered
    with app.tg.sent empty, so the silence sweep stood down for a run he never
    got."""
    async def refuse(t, *a, **k):
        return None

    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, refuse)


def test_a_falsy_file_send_beside_a_refused_line_keeps_the_task_open(tmp_path):
    """ONLY A TRUTHY SEND IS A SEND (12-17). A transport that answers None has
    taken nothing, so a file it never took cannot be the reason the task is
    called delivered."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid, p = _task_with_a_file(app, tmp_path)
    _refuse_quietly(app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": [p]}), 30))
        assert not app.tg.sent, app.tg.sent
        assert not app.store.task_get(tid)["delivered"], (
            "nothing was on the wire and the task was closed")
    finally:
        srv.stop()


def test_an_app_only_host_delivers_its_document(tmp_path):
    """THE APP TOOK THE FILE (12-17). NullTG is app-only: no chat at all, and
    the app mirror is the front door. Its send_document answered None, so once
    only a truthy send counts, a document the app did take was not counted, the
    task stayed open, and the silence sweep spoke for a delivery that happened.
    The honest answer from that transport is True: the app has the file."""
    from solus.telegram import NullTG
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid, p = _task_with_a_file(app, tmp_path)
    app.tg = NullTG()
    try:
        asyncio.run(asyncio.wait_for(app._deliver(
            {"task_id": tid, "ok": False, "text": "", "files": [p]}), 30))
        assert app.store.task_get(tid)["delivered"], (
            "the app took the file and the task was left open")
    finally:
        srv.stop()
