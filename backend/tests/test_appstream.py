"""Robust app streaming: a cancel mid-stream stops cleanly and keeps the
partial draft in history; a reconnect resumes without duplicated deltas."""

import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_core import FakeTG, make_cfg, run

from solus.agent import CHAT_SESSION, Solus
from solus.appapi import AppAPI
from solus.config import Provider
from solus.llm import LLM
from solus.store import Store


class DripLLM:
    """SSE chat-completions server that drips content chunks with a gap,
    so a test can cancel mid-stream."""

    def __init__(self, chunks, gap=0.1):
        outer = self
        self.requests = []

        class H(BaseHTTPRequestHandler):
            def do_POST(inner):
                n = int(inner.headers.get("Content-Length", 0))
                body = json.loads(inner.rfile.read(n) or b"{}")
                outer.requests.append(body)
                # A PROVIDER ANSWERS THE REQUEST IT WAS ASKED (12-17): this
                # fake used to stream SSE at every POST, including a
                # non-streaming one. A turn that is not streamed (a light
                # turn is buffered on purpose) then got an SSE body where
                # JSON was expected, the client counted it as a 5xx, retried,
                # and parked the turn as rate-limited - so the test failed
                # with "the saved row is the rate-limit reply" instead of
                # saying the turn never streamed at all.
                if not body.get("stream"):
                    inner.send_response(200)
                    inner.send_header("Content-Type", "application/json")
                    inner.end_headers()
                    inner.wfile.write(json.dumps({"choices": [{
                        "message": {"role": "assistant",
                                    "content": "".join(chunks)}}]}).encode())
                    inner.wfile.flush()
                    return
                inner.send_response(200)
                inner.send_header("Content-Type", "text/event-stream")
                inner.end_headers()
                for c in chunks:
                    ev = {"choices": [{"delta": {"content": c}}]}
                    try:
                        inner.wfile.write(
                            f"data: {json.dumps(ev)}\n\n".encode())
                        inner.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    time.sleep(gap)
                try:
                    inner.wfile.write(b"data: [DONE]\n\n")
                    inner.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def make_stream_app(tmp_path, chunks, gap=0.1):
    srv = DripLLM(chunks, gap)
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [Provider(name="p1", base_url=srv.url,
                                       api_key_env="K1", model="m1")])
    cfg.require_search = False
    cfg.app_api = True
    cfg.app_port = 0                      # ephemeral: no clashes between tests
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    return app, srv


async def post(api, path):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    w.write((f"POST {path} HTTP/1.1\r\nHost: x\r\n"
             f"Authorization: Bearer {api.token}\r\n"
             f"Content-Length: 0\r\n\r\n").encode())
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    return int(head.split()[1]), payload


async def read_events(api, n, since=None, last_event_id=None):
    """Open /v1/events, read n events, drop the connection."""
    q = f"?since={since}" if since is not None else ""
    extra = (f"Last-Event-ID: {last_event_id}\r\n"
             if last_event_id is not None else "")
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    w.write((f"GET /v1/events{q} HTTP/1.1\r\nHost: x\r\n"
             f"Authorization: Bearer {api.token}\r\n{extra}\r\n").encode())
    await w.drain()
    await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    evs = []
    for _ in range(n):
        raw = await asyncio.wait_for(r.readuntil(b"\n\n"), 5)
        ev_id = None
        data = None
        for line in raw.decode().splitlines():
            if line.startswith("id: "):
                ev_id = int(line[4:])
            if line.startswith("data: "):
                data = json.loads(line[6:])
        evs.append((ev_id, data))
    w.close()
    return evs


def test_cancel_mid_stream_stops_cleanly_and_keeps_partial(tmp_path):
    app, srv = make_stream_app(
        tmp_path, ["alpha ", "beta ", "gamma ", "delta "] * 6, gap=0.3)

    async def go():
        await app.appapi.start()
        item = {"text": "tell me a story about a lighthouse keeper who counts the ships that pass in the night, and what she writes in the log when one of them turns back toward the shore instead of going on", "source": "app",
                "message_id": -1}
        t = asyncio.ensure_future(app.handle(item))
        deltas = []
        for _ in range(200):                    # wait for the stream
            deltas = [e for e in app.appapi.events_since(0)
                      if e["type"] == "delta"]
            if deltas:
                break
            await asyncio.sleep(0.02)
        assert deltas, "stream never started"
        status, body = await post(app.appapi, "/v1/stop")
        assert status == 200 and json.loads(body)["ok"]
        try:
            await asyncio.wait_for(t, 20)      # slack for a loaded box
        except asyncio.CancelledError:
            pass
        assert t.done()
        evs = app.appapi.events_since(0)
        types = [e["type"] for e in evs]
        # clean stop: a stop event, no delta after the last one, and
        # the turn closes
        assert "stop" in types
        last_delta = max(i for i, x in enumerate(types) if x == "delta")
        assert "delta" not in types[last_delta + 1:]
        assert "turn_end" in types[last_delta:]
        # partial draft kept in history, marked as stopped
        partial = "".join(e["text"] for e in evs if e["type"] == "delta")
        rows = app.store.db.execute(
            "SELECT role, content FROM messages WHERE session = ? "
            "ORDER BY id", (CHAT_SESSION,)).fetchall()
        kept = [c for r, c in rows if r == "assistant"]
        assert kept and kept[-1].endswith("[stopped]")
        assert kept[-1].startswith(partial.strip()[:20])
        await app.appapi.stop()

    run(go())
    srv.stop()


def test_stop_with_nothing_running_is_a_clean_noop(tmp_path):
    app, srv = make_stream_app(tmp_path, ["x"])

    async def go():
        await app.appapi.start()
        status, body = await post(app.appapi, "/v1/stop")
        assert status == 200
        assert json.loads(body)["ok"]
        evs = app.appapi.events_since(0)
        assert [e["type"] for e in evs] == ["stop"]
        await app.appapi.stop()

    run(go())
    srv.stop()


def test_reconnect_resumes_without_duplicated_deltas(tmp_path):
    st = Store(str(tmp_path))
    api = AppAPI(st, str(tmp_path), on_message=lambda i: None,
                 token="tok", port=0)

    async def go():
        await api.start()
        api.emit("delta", text="c0")
        api.emit("delta", text="c1")
        first = await read_events(api, 2, since=0)      # app drops here
        assert [e[1]["text"] for e in first] == ["c0", "c1"]
        api.emit("delta", text="c2")                    # sent while away
        api.emit("delta", text="c3")
        # reconnect with the last seq seen: only the missed events arrive
        second = await read_events(api, 2, since=first[-1][0])
        assert [e[1]["text"] for e in second] == ["c2", "c3"]
        # same via the Last-Event-ID header a browser EventSource sends
        third = await read_events(api, 2, last_event_id=first[-1][0])
        assert [e[1]["text"] for e in third] == ["c2", "c3"]
        seqs = [e[0] for e in first + second]
        assert len(seqs) == len(set(seqs))              # no duplicates
        await api.stop()

    run(go())


def test_stop_keeps_partial_even_when_cancel_surfaces_as_another_error(tmp_path):
    """On newer Pythons a stream cancel can come up as a transport error;
    a turn the owner stopped still keeps its draft marked [stopped]."""
    app, srv = make_stream_app(tmp_path, ["x "] * 3)

    async def fake_inner(msgs, **kw):
        kw["_on_delta"]("half an answer")
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise RuntimeError("transport closed")     # not a CancelledError

    app._chat_inner = fake_inner

    async def go():
        t = asyncio.ensure_future(app._front_wrap())

        await asyncio.sleep(0.05)
        await app.stop_all()
        try:
            await asyncio.wait_for(t, 5)
        except BaseException:
            pass
    app._front_tasks_probe = None

    async def front():
        app._front_tasks.add(asyncio.current_task())
        await app._chat([{"role": "user", "content": "hi"}], _stream_app=True)
    app._front_wrap = front
    run(go())
    rows = app.store.db.execute(
        "SELECT role, content FROM messages WHERE session = ? ORDER BY id",
        (CHAT_SESSION,)).fetchall()
    assert [c for r, c in rows if r == "assistant"] == ["half an answer [stopped]"]
    srv.stop()


def test_stop_waits_for_the_turn_to_save_its_partial(tmp_path):
    """The turn runs in an inner task: /stop must not finish before that
    task has saved the draft (cancel after one delta, slow cleanup)."""
    app, srv = make_stream_app(tmp_path, ["alpha "] * 4, gap=0.3)

    async def go():
        await app.appapi.start()
        t = asyncio.ensure_future(app.handle(
            {"text": "tell me a story about a lighthouse keeper who counts the ships that pass in the night, and what she writes in the log when one of them turns back toward the shore instead of going on", "source": "app", "message_id": -1}))
        for _ in range(200):
            if [e for e in app.appapi.events_since(0) if e["type"] == "delta"]:
                break
            await asyncio.sleep(0.02)
        real = app.store.add_message

        def slow_add(*a, **k):
            return real(*a, **k)
        app.store.add_message = slow_add
        orig = app._chat_inner

        async def slow_cancel(msgs, **kw):
            try:
                return await orig(msgs, **kw)
            except asyncio.CancelledError:
                await asyncio.sleep(0.2)       # cleanup takes a while
                raise
        app._chat_inner = slow_cancel
        await asyncio.sleep(0.05)
        await app.stop_all()
        try:
            await asyncio.wait_for(t, 5)
        except asyncio.CancelledError:
            pass
        rows = app.store.db.execute(
            "SELECT role, content FROM messages WHERE session = ? ORDER BY id",
            (CHAT_SESSION,)).fetchall()
        assert any(r["role"] == "assistant" and r["content"].endswith("[stopped]") for r in rows), [tuple(r) for r in rows]
        await app.appapi.stop()
    run(go())
    srv.stop()


def test_actually_stop_cancels_the_streaming_reply(tmp_path):
    app, srv = make_stream_app(tmp_path, ["alpha "] * 20, gap=0.3)

    async def go():
        await app.appapi.start()
        t = asyncio.ensure_future(app._safe_handle(
            {"text": "List 1 to 60", "source": "app", "message_id": 11}))
        for _ in range(200):
            if [e for e in app.appapi.events_since(0) if e["type"] == "delta"]:
                break
            await asyncio.sleep(0.02)
        await asyncio.wait_for(app._safe_handle(
            {"text": "Actually stop", "source": "app", "message_id": 12}), 10)
        try:
            await asyncio.wait_for(t, 10)
        except asyncio.CancelledError:
            pass
        assert t.done()
        rows = app.store.db.execute(
            "SELECT role, content FROM messages WHERE session = ? ORDER BY id",
            (CHAT_SESSION,)).fetchall()
        assert any(r["role"] == "assistant" and r["content"].endswith("[stopped]") for r in rows), [tuple(r) for r in rows]
        await app.appapi.stop()
    run(go())
    srv.stop()
