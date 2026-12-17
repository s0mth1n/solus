"""A provider that ignores stream=false is answering, not failing.

Measured 12-17 on the real client path, not inferred: a server that answers
every POST with an event stream, called through LLM.chat() (one JSON answer
asked for), produced two POSTs, then

  AllProvidersDown: all providers unavailable, retry in 300s
  down_reason['p1'] = "_BadResponse: p1 malformed: non-JSON body"

because a 200 body that is not JSON raised _BadResponse, and the chain
classifies that as a 5xx. A light turn is buffered on purpose, so it asks for
one JSON answer: against such a provider every short chat message parked for
five minutes and he was told all his models were rate-limited when one had
just answered.

These tests pin the reading, the sniff for a mislabelled body, and the two
things that must not change: a real JSON answer, and an empty answer staying
an empty answer rather than becoming a server fault.
"""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from solus.config import Provider
from solus.llm import AllProvidersDown, LLM

from test_core import make_cfg


class StreamAlwaysServer:
    """Answers every POST with SSE, whatever `stream` the request asked for."""

    def __init__(self, chunks=("Hel", "lo"), content_type="text/event-stream",
                 body_prefix=""):
        self.requests = []

        class H(BaseHTTPRequestHandler):
            def do_POST(inner):
                n = int(inner.headers.get("Content-Length", 0))
                self.requests.append(json.loads(inner.rfile.read(n) or b"{}"))
                inner.send_response(200)
                inner.send_header("Content-Type", content_type)
                inner.end_headers()
                inner.wfile.write(body_prefix.encode())
                for c in chunks:
                    ev = {"choices": [{"delta": {"content": c}}]}
                    inner.wfile.write(
                        ("data: " + json.dumps(ev) + "\n\n").encode())
                inner.wfile.write(b"data: [DONE]\n\n")
                inner.wfile.flush()

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever,
                         daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def _llm(tmp_path, srv):
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [Provider(name="p1", base_url=srv.url,
                                       api_key_env="K1", model="m1")])
    cfg.require_search = False
    return LLM(cfg)


def _ask(llm):
    return asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                                max_tokens=64))


def test_an_sse_body_answers_a_non_streaming_request(tmp_path):
    srv = StreamAlwaysServer()
    try:
        llm = _llm(tmp_path, srv)
        out = _ask(llm)
        assert out["content"] == "Hello", out
        assert len(srv.requests) == 1, (
            "the provider was called again: a body that answered was counted "
            "as a fault and retried")
        assert not getattr(llm, "_down_reason", {}), llm._down_reason
        assert not getattr(llm, "_down_until", {}), llm._down_until
    finally:
        srv.stop()


def test_a_mislabelled_sse_body_is_read_too(tmp_path):
    """Some providers send a stream with a JSON content type. The body is the
    fact, not the header."""
    srv = StreamAlwaysServer(content_type="application/json")
    try:
        llm = _llm(tmp_path, srv)
        assert _ask(llm)["content"] == "Hello"
    finally:
        srv.stop()


def test_a_real_json_answer_is_untouched(tmp_path):
    class JsonServer(StreamAlwaysServer):
        pass

    class H(BaseHTTPRequestHandler):
        def do_POST(inner):
            n = int(inner.headers.get("Content-Length", 0))
            inner.rfile.read(n)
            data = json.dumps({"choices": [{"message": {
                "role": "assistant", "content": "plain"}}]}).encode()
            inner.send_response(200)
            inner.send_header("Content-Type", "application/json")
            inner.send_header("Content-Length", str(len(data)))
            inner.end_headers()
            inner.wfile.write(data)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        os.environ["K1"] = "test"
        cfg = make_cfg(tmp_path, [Provider(name="p1", base_url=url,
                                           api_key_env="K1", model="m1")])
        cfg.require_search = False
        assert _ask(LLM(cfg))["content"] == "plain"
    finally:
        httpd.shutdown()


def test_an_empty_sse_body_is_empty_not_a_server_fault(tmp_path):
    srv = StreamAlwaysServer(chunks=())
    try:
        llm = _llm(tmp_path, srv)
        try:
            _ask(llm)
            raise AssertionError("an empty stream was returned as an answer")
        except AllProvidersDown as e:
            # an empty answer is its own thing: a short retry and an honest
            # "empty answer", never the 5xx bench a malformed body got
            assert e.retry_after <= 30, e.retry_after
            assert llm._down_reason.get("p1") == "empty answer", llm._down_reason
            assert not llm._down_until, llm._down_until
    finally:
        srv.stop()
