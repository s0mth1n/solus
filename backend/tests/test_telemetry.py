"""Traces over OTLP: a turn's events leave the process as spans, and nothing
leaves it until he points Solus at a collector.

The test runs a real loopback collector, so the wire is proved - the path, the
content type and the OTLP JSON body - not just the dict that would have been
sent. A collector that refuses the connection is proved too: his turn still
happens and the spans wait instead of vanishing.
"""
import asyncio
import json
import time

from stick import telemetry
from test_core import make_app


def _app(tmp_path, endpoint=""):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    app.tg.owner_id = 42
    app.cfg.telemetry_otlp_endpoint = endpoint
    telemetry.reset()
    return app, srv


def _say(app, text, mid=1):
    async def go():
        await app.handle({"text": text, "message_id": mid})
        await asyncio.sleep(0.5)
    asyncio.run(go())


class Collector:
    """A loopback OTLP/HTTP endpoint that keeps what it was sent."""

    def __init__(self):
        self.requests = []
        self.server = None

    async def start(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}"

    async def _handle(self, reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        n = 0
        for line in lines[1:]:
            if line.lower().startswith("content-length:"):
                n = int(line.split(":")[1].strip())
        body = await reader.readexactly(n) if n else b""
        self.requests.append((lines[0], dict(
            (k.lower(), v.strip()) for k, _, v in
            (l.partition(":") for l in lines[1:] if ":" in l)), body))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
        await writer.drain()
        writer.close()

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()


def test_nothing_is_kept_or_sent_until_he_sets_an_endpoint(tmp_path):
    app, srv = _app(tmp_path, "")
    sent = []
    real = telemetry._send

    async def spy(url, body):
        sent.append(url)
        return True
    telemetry._send = spy
    try:
        _say(app, "hi")
        assert sent == []
        assert telemetry.stats()["buffered"] == 0
        assert telemetry.stats()["sent"] == 0
        assert asyncio.run(telemetry.flush(app.cfg)) == 0
        assert sent == []
    finally:
        telemetry._send = real
        srv.stop()


def test_a_turn_reaches_a_collector_as_otlp_spans(tmp_path):
    async def go():
        col = Collector()
        url = await col.start()
        app, srv = _app(tmp_path, url)
        try:
            await app.handle({"text": "hi there", "message_id": 1})
            # TWO SIDES, AND THE TEST USED TO READ THE EARLIER ONE (#481).
            # The collector records a request when it has read the body, which
            # is before it answers; the counter this test asserts on is raised
            # by flush() after _send returns. Waiting only on the collector
            # left the assertion reading a counter the client had not reached
            # yet, and the gap is however long the reply, the client and the
            # scheduler take - microseconds on an idle box, long enough to
            # lose the race under a loaded one. Wait for the state asserted
            # on, which is the counter, and let the collector's copy be the
            # proof the wire carried it.
            for _ in range(100):
                if col.requests and telemetry.stats()["sent"]:
                    break
                await asyncio.sleep(0.05)
            assert col.requests, "nothing reached the collector"
            first, headers, body = col.requests[0]
            assert first.startswith("POST /v1/traces ")
            assert headers["content-type"] == "application/json"
            doc = json.loads(body)
            spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
            names = [s["name"] for s in spans]
            assert "turn_end" in names
            assert "inbound" in names
            res = {a["key"]: a["value"] for a in
                   doc["resourceSpans"][0]["resource"]["attributes"]}
            assert res["service.name"]["stringValue"] == "solus"
            span = spans[names.index("turn_end")]
            assert span["traceId"] and len(span["traceId"]) == 32
            assert span["spanId"] and len(span["spanId"]) == 16
            assert span["startTimeUnixNano"] == span["endTimeUnixNano"]
            assert span["startTimeUnixNano"].isdigit()
            assert telemetry.stats()["sent"] >= len(spans)
            assert telemetry.stats()["buffered"] == 0
        finally:
            await col.stop()
            srv.stop()
    asyncio.run(go())


def test_the_payload_is_otlp_json(tmp_path):
    doc = telemetry.payload([
        telemetry._span("turn_end", {"path": "model", "n": 3,
                                     "ok": True}, time.time())])
    span = doc["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    attrs = {a["key"]: a["value"] for a in span["attributes"]}
    assert attrs["path"] == {"stringValue": "model"}
    assert attrs["n"] == {"doubleValue": 3.0}
    assert attrs["ok"] == {"boolValue": True}
    assert doc["resourceSpans"][0]["scopeSpans"][0]["scope"]["name"] \
        == "stick.trace"


def test_a_dead_collector_costs_him_nothing_and_keeps_the_spans(tmp_path):
    # a port nothing listens on: the connect fails at once
    app, srv = _app(tmp_path, "http://127.0.0.1:9")
    try:
        _say(app, "hi")
        assert app.tg.sent, "his turn still got a reply"
        assert telemetry.stats()["sent"] == 0
        assert telemetry.stats()["buffered"] > 0
    finally:
        srv.stop()


def test_the_buffer_is_capped_so_a_dead_collector_cannot_grow_it(tmp_path):
    app, srv = _app(tmp_path, "http://127.0.0.1:9")
    try:
        for i in range(telemetry.CAP + 40):
            telemetry.note(app.cfg, "tool_call", {"i": i}, time.time())
        assert telemetry.stats()["buffered"] == telemetry.CAP
        assert telemetry.stats()["dropped"] >= 40
    finally:
        srv.stop()


def test_one_message_is_one_trace_and_the_next_is_its_own(tmp_path):
    async def go():
        col = Collector()
        url = await col.start()
        app, srv = _app(tmp_path, url)
        try:
            for mid, text in ((1, "first"), (2, "second")):
                await app.handle({"text": text, "message_id": mid})
                for _ in range(100):
                    if len(col.requests) >= mid:
                        break
                    await asyncio.sleep(0.05)
            assert len(col.requests) >= 2, len(col.requests)
            ids = []
            for _, _, body in col.requests[:2]:
                spans = json.loads(body)["resourceSpans"][0]["scopeSpans"][0]["spans"]
                ids.append({s["traceId"] for s in spans})
            assert len(ids[0]) == 1, ids[0]      # one turn, one trace
            assert len(ids[1]) == 1, ids[1]
            assert ids[0] != ids[1]              # the next turn is its own
        finally:
            await col.stop()
            srv.stop()
    asyncio.run(go())
