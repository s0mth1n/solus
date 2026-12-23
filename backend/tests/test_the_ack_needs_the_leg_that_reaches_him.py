"""The ack is marked told only when the leg that reaches him took the line.

Live on the box (12-18): the app showed "Checking that now. I'll send you the
result when it's done." every 20 to 40 seconds for hours while Telegram refused
every send. The ack was judged by one number, and that number came from a layer
that had already decided the app's copy was good enough.

`MirrorTG` now says which leg took the line. This asks the leg that reaches him:
the real transport, except on an app-only transport where the app is the front
door and the only leg there is. So a line the app showed and Telegram refused is
not "he was told", and the sweep keeps its bounded retry with a trace that names
the leg that refused.
"""
import asyncio

from stick import agent as A
from stick import mirror
from test_core import make_app


class _Refusing:
    has_message_ids = True

    async def send(self, text, reply_to=None, buttons=None):
        return None

    async def close(self):
        pass


class _Working:
    has_message_ids = True

    def __init__(self):
        self.sent = []

    async def send(self, text, reply_to=None, buttons=None):
        self.sent.append(text)
        return 4242

    async def close(self):
        pass


class _Api:
    def __init__(self, works=True):
        self.works = works
        self.events = []

    def emit(self, type_, **kw):
        if not self.works:
            raise RuntimeError("no app")
        self.events.append((type_, kw.get("text")))
        return 1


def _turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    tid = app.store.task_create("check the water filter", "check it",
                                origin_msg=1)
    traces = []
    real_trace = app.trace
    app.trace = lambda event, **kw: (traces.append((event, kw)),
                                     real_trace(event, **kw))[1]
    return app, srv, tid, traces


def test_a_line_only_the_app_took_does_not_mark_the_task_told(tmp_path):
    app, srv, tid, traces = _turn(tmp_path)
    try:
        api = _Api()
        app.tg = mirror.MirrorTG(_Refusing(), api)
        ok = asyncio.run(app._ack_task(tid, origin=1, ask="check the water filter"))
        assert ok is False, ok
        assert not app.store.task_acked(tid), \
            "it recorded an ack he never got"
        assert api.events, "the app was not even shown the line"
        legs = [kw.get("leg") for ev, kw in traces if ev == "task_ack_not_sent"]
        assert legs and legs[0] == "real", traces
    finally:
        srv.stop()


def test_a_line_the_real_transport_took_marks_the_task_told(tmp_path):
    app, srv, tid, traces = _turn(tmp_path)
    try:
        real = _Working()
        app.tg = mirror.MirrorTG(real, _Api())
        ok = asyncio.run(app._ack_task(tid, origin=1, ask="check the water filter"))
        assert ok is True, ok
        assert app.store.task_acked(tid)
        assert real.sent, real.sent
    finally:
        srv.stop()


def test_an_app_that_is_not_there_is_not_a_delivery_either(tmp_path):
    """Neither leg took it: not told, and the trace does not name a leg that
    was never configured."""
    app, srv, tid, traces = _turn(tmp_path)
    try:
        app.tg = mirror.MirrorTG(_Refusing(), _Api(works=False))
        ok = asyncio.run(app._ack_task(tid, origin=1, ask="check the water filter"))
        assert ok is False, ok
        assert not app.store.task_acked(tid)
    finally:
        srv.stop()


def test_an_app_origin_ack_is_marked_told_and_written_once(tmp_path):
    """The case that was biting on the box (12-18).

    He wrote in the app, so the ack's reply_to is negative, MirrorTG emits the
    line into the app and returns 0 by design, and the real transport is never
    asked. That line did reach him. It used to read as nothing going out,
    because MirrorTG does not declare has_message_ids and so counted as a
    transport that reports ids: the ack was never marked, and every sweep pass
    emitted another "Checking that now" row - 64 of them over hours.
    """
    app, srv, tid, traces = _turn(tmp_path)
    try:
        api = _Api()
        app.tg = mirror.MirrorTG(_Refusing(), api)
        ok = asyncio.run(app._ack_task(tid, origin=-7,
                                       ask="check the water filter"))
        assert ok is True, ok
        assert app.store.task_acked(tid), \
            "a line the app took was not recorded as told"
        n = len(api.events)
        asyncio.run(app._ack_task(tid, origin=-7,
                                  ask="check the water filter"))
        assert len(api.events) == n, api.events
    finally:
        srv.stop()
