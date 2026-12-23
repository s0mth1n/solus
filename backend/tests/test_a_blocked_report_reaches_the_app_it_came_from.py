"""A blocked report for an app request never reached the app.

Live 12-19 on the deployed box: a malformed PDF came in through /v1/message,
the work finished, and the model produced the right report - it said it could
not extract anything, named the 90 bytes and the header, and did not invent
content. The conversation had nothing after "Working on read bad.pdf now."
The journal said `blocked_report_origin_unreplyable` and then
`blocked_report`, and the task row said delivered.

Three faults, all on the blocked branch of _deliver_inner, and the first two
point the same way - which is why nothing arrived rather than something
arriving in the wrong place:

1. `_replyable_origin` is `int(origin) > 0`, so every app origin (a negative
   /v1/message id) is judged unreplyable. That judgement is wrong for this
   channel: with the app api on, `tg` is MirrorTG, and its negative branch
   emits the line into app_history - the one leg that reaches him in the app.
2. The branch then sets `_went = 0` and asks `_went_ok(0)`. `_went_ok` read
   `self.tg.last_legs`, a dict that describes the LAST send rather than this
   one, so the turn's ack (an app reply, `"app": True`) answered for a pass
   that had sent nothing. The proactive fallback was skipped and
   `_mark_delivered` ran on a value no send produced.
3. The fallback was broken too: `send_proactive` on MirrorTG forwarded
   straight to the real transport, so even when it ran the app leg was never
   emitted and the report would have gone to Telegram only.

The tests drive the real app api: a real POST to /v1/message, the real
outbox and app_history, the real MirrorTG. Only the turn itself is stubbed,
because the turn is not what went wrong.
"""
import asyncio
import json

from stick import mirror
from stick.appapi import AppAPI
from test_core import FakeTG, make_app, run

REPORT = ("I could not extract anything from bad.pdf. It is 90 bytes and its "
          "header is not a readable PDF header, so I did not guess at what "
          "was in it.\nSTATUS: BLOCKED")


def _api_on(app):
    """The real app api on this agent's store, and the real MirrorTG."""
    got = []

    def on_message(item):
        got.append(item)

    app.appapi = AppAPI(app.store, str(app.cfg.data_dir),
                        on_message=on_message, token="tok", port=0)
    app.tg = mirror.MirrorTG(app.tg, app.appapi)
    return got


async def _post(api, text):
    """One real POST /v1/message over loopback, as the app sends it."""
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    body = json.dumps({"text": text}).encode()
    w.write(b"POST /v1/message HTTP/1.1\r\nHost: x\r\n"
            b"Authorization: Bearer tok\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
            + body)
    await w.drain()
    resp = await r.read()
    w.close()
    _head, _, payload = resp.partition(b"\r\n\r\n")
    return json.loads(payload or b"{}")


def _agent_rows(app):
    rows = app.store.db.execute(
        "SELECT type, text FROM app_history WHERE role='agent' ORDER BY id"
    ).fetchall()
    return [(r["type"], r["text"] or "") for r in rows]


def _agent_words(app):
    return " ".join(t for _k, t in _agent_rows(app))


def _blocked(app, origin):
    tid = app.store.task_create("Read bad.pdf", "Read it", origin_msg=origin)
    app.store.task_finish(tid, "blocked", REPORT, [])
    return tid


def test_a_blocked_report_for_an_app_request_lands_in_the_conversation(
        tmp_path):
    """The live shape, end to end: post through the app api, the turn says
    its ack in the app, then the task ends blocked. The report has to be in
    app_history, and the row may only say delivered because it is there."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        got = _api_on(app)

        async def go():
            await app.appapi.start()
            try:
                await _post(app.appapi, "read bad.pdf")
                for _ in range(100):        # the api delivers on its own task
                    if got:
                        break
                    await asyncio.sleep(0.02)
                assert got, "the app api never delivered the message"
                origin = got[0]["message_id"]
                assert origin < 0, origin   # an app id, as the app sends it
                # the turn's own ack, through the app leg: this is the send
                # whose legs the blocked branch used to inherit
                await app._say("Working on read bad.pdf now.", reply_to=origin)
                assert "Working on read bad.pdf now." in _agent_words(app)
                tid = _blocked(app, origin)
                await app._deliver({"task_id": tid, "ok": False,
                                    "text": REPORT, "files": []})
                return tid
            finally:
                await app.appapi.stop()

        tid = run(go())
        said = _agent_words(app)
        assert "could not extract anything from bad.pdf" in said, said
        # A REPORT ANSWERS THE ASK, IT IS NOT A BROADCAST (12-19): it belongs
        # in the conversation it came from, as a reply, not on the notice
        # route - which is what "the origin is unreplyable" turned it into.
        assert any(k == "reply" and "could not extract anything" in t
                   for k, t in _agent_rows(app)), _agent_rows(app)
        assert app.store.task_get(tid)["delivered"], "the report was not marked"
    finally:
        srv.stop()


def test_a_pass_that_sent_nothing_is_never_delivered(tmp_path):
    """`_went_ok(0)` after a successful app reply answered True, because
    `last_legs` described the reply. A value no send produced is not evidence
    of a delivery, whatever the transport did last."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        got = _api_on(app)

        async def go():
            await app.appapi.start()
            try:
                await _post(app.appapi, "hello")
                for _ in range(100):
                    if got:
                        break
                    await asyncio.sleep(0.02)
                origin = got[0]["message_id"]
                went = await app._say("a line for the app", reply_to=origin)
                assert app._went_ok(went), "the app leg did not count as said"
                assert not app._went_ok(0), (
                    "a value from no send inherited the last send's legs")
                assert not app._went_ok(False)
            finally:
                await app.appapi.stop()

        run(go())
    finally:
        srv.stop()


def test_the_proactive_fallback_speaks_in_the_app_too(tmp_path):
    """When the app leg refuses, the fallback is the notice route - and on a
    box whose front door is the app, a notice that skips the app leg is a
    notice he never sees."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        got = _api_on(app)

        async def go():
            await app.appapi.start()
            try:
                await _post(app.appapi, "read bad.pdf")
                for _ in range(100):
                    if got:
                        break
                    await asyncio.sleep(0.02)
                origin = got[0]["message_id"]

                real_emit = app.appapi.emit

                def refuse_the_reply(type_, **kw):
                    # the app leg refuses the reply; a notice still gets in
                    if type_ == "reply":
                        raise RuntimeError("the app stream is down")
                    return real_emit(type_, **kw)

                app.appapi.emit = refuse_the_reply
                tid = _blocked(app, origin)
                await app._deliver({"task_id": tid, "ok": False,
                                    "text": REPORT, "files": []})
                return tid
            finally:
                await app.appapi.stop()

        tid = run(go())
        assert app.store.task_get(tid)["delivered"], "the report was not marked"
        # the notice route reached the transport AND the app: on this box the
        # app is the front door, and a notice that skips it is a notice he
        # never sees
        assert any("could not extract anything" in t for _k, t in app.tg.sent), \
            app.tg.sent
        assert "could not extract anything from bad.pdf" in _agent_words(app), \
            _agent_words(app)
    finally:
        srv.stop()


def test_a_negative_origin_without_the_app_api_stays_unreplyable(tmp_path):
    """The 12-18 fix stands: with no app api there is no app leg, so a
    negative id has no route and the proactive fan-out is the only one."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert app.appapi is None
        assert isinstance(app.tg, FakeTG)
        assert not app._replyable_origin(-1797557759928)
        assert app._replyable_origin(77)
    finally:
        srv.stop()
