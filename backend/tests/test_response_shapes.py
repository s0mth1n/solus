"""Which 200s are the provider answering, and which are a fault?

Swept 12-17 on the real client path (LLM.chat, one JSON answer asked for)
against one server per shape. Before this change:

  html_200        2 POSTs  AllProvidersDown 300s  "_BadResponse: malformed: non-JSON body"
  empty_200       2 POSTs  AllProvidersDown 300s  "_BadResponse: malformed: non-JSON body"
  json_error_200  2 POSTs  AllProvidersDown 300s  "_BadResponse: malformed: {"error": ..."
  anthropic_200   2 POSTs  AllProvidersDown 300s  "_BadResponse: malformed: {"content": ..."
  null_content    2 POSTs  AllProvidersDown 5s    "empty answer"
  sse_textplain   1 POST   the answer

So three shapes were counted as provider faults while the provider was
answering: its own error object (which names the real cause and is thrown
away), an empty body (which is an empty answer, not a malformed one), and a
completion in the native envelope (the answer, unread). The fourth, an HTML
page, is a real fault - something in front of the provider - but "malformed"
told a reader nothing they could act on.

These tests pin each of them, and the real JSON answer that must not change.
"""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from solus.config import Provider
from solus.llm import AllProvidersDown, LLM

from test_core import make_cfg


def _serve(status, ctype, body):
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_POST(inner):
            n = int(inner.headers.get("Content-Length", 0))
            inner.rfile.read(n)
            hits.append(1)
            raw = body.encode()
            inner.send_response(status)
            inner.send_header("Content-Type", ctype)
            inner.send_header("Content-Length", str(len(raw)))
            inner.end_headers()
            inner.wfile.write(raw)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, hits


def _ask(tmp_path, status, ctype, body):
    httpd, hits = _serve(status, ctype, body)
    try:
        os.environ["K1"] = "test"
        cfg = make_cfg(tmp_path, [Provider(
            name="p1", base_url=f"http://127.0.0.1:{httpd.server_address[1]}",
            api_key_env="K1", model="m1")])
        cfg.require_search = False
        llm = LLM(cfg)
        try:
            out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                                       max_tokens=64))
            return out, llm, hits
        except AllProvidersDown as e:
            return e, llm, hits
    finally:
        httpd.shutdown()


def test_a_200_error_body_is_the_providers_error_not_malformed(tmp_path):
    """The provider said "upstream rate limit exceeded" in a 200. That is a
    rate limit with the provider's own words, not a five minute 5xx bench."""
    body = json.dumps({"error": {"message": "upstream rate limit exceeded",
                                 "code": 429}})
    got, llm, _hits = _ask(tmp_path, 200, "application/json", body)
    assert isinstance(got, AllProvidersDown), got
    assert got.retry_after <= 120, got.retry_after
    reason = str(llm._down_reason.get("p1") or "")
    assert "malformed" not in reason, reason
    assert "429" in reason, reason
    assert "upstream rate limit exceeded" in reason, (
        "the provider's own words did not reach the reason: a reader gets a "
        f"duration and not the cause it named ({reason!r})")


def test_a_200_empty_body_is_an_empty_answer_not_a_5xx(tmp_path):
    got, llm, _hits = _ask(tmp_path, 200, "application/json", "")
    assert isinstance(got, AllProvidersDown), got
    assert got.retry_after <= 30, got.retry_after
    assert llm._down_reason.get("p1") == "empty answer", llm._down_reason


def test_a_200_html_page_says_what_it_is(tmp_path):
    """A WAF or proxy page is a real fault, and the reason has to say so:
    "malformed" sent a reader looking at the model."""
    got, llm, _hits = _ask(tmp_path, 200, "text/html",
                           "<html><body>502 Bad Gateway</body></html>")
    assert isinstance(got, AllProvidersDown), got
    reason = str(llm._down_reason.get("p1") or "")
    assert "HTML" in reason or "html" in reason, reason
    assert "in front of the provider" in reason, reason


def test_a_200_in_the_native_envelope_is_read(tmp_path):
    body = json.dumps({"content": [{"type": "text", "text": "hello"}],
                       "stop_reason": "end_turn"})
    got, _llm, hits = _ask(tmp_path, 200, "application/json", body)
    assert not isinstance(got, AllProvidersDown), got
    assert got["content"] == "hello", got
    assert len(hits) == 1, hits


def test_a_real_json_answer_is_still_an_answer(tmp_path):
    body = json.dumps({"choices": [{"message": {
        "role": "assistant", "content": "plain"}}]})
    got, _llm, _hits = _ask(tmp_path, 200, "application/json", body)
    assert not isinstance(got, AllProvidersDown), got
    assert got["content"] == "plain", got


def test_a_streaming_429_carries_the_providers_words_too(tmp_path):
    """The third raise site (gate 7, 12-17): the SSE reader has the body in a
    local `text` and raised without it, so a 429 on a streaming request read
    "429 for 60s" while the same 429 on the JSON path carried the sentence."""
    body = json.dumps({"error": {"message": "slow down, upstream is saturated"}})
    httpd, _hits = _serve(429, "application/json", body)
    try:
        os.environ["K1"] = "test"
        cfg = make_cfg(tmp_path, [Provider(
            name="p1", base_url=f"http://127.0.0.1:{httpd.server_address[1]}",
            api_key_env="K1", model="m1")])
        cfg.require_search = False
        llm = LLM(cfg)
        try:
            asyncio.run(llm.chat_stream(
                [{"role": "user", "content": "hi"}],
                on_delta=lambda t: None))
            raise AssertionError("a 429 was returned as an answer")
        except AllProvidersDown:
            pass
        reason = str(llm._down_reason.get("p1") or "")
        assert "429" in reason, reason
        assert "upstream is saturated" in reason, (
            "the streaming 429 dropped the provider's sentence: "
            f"{reason!r}")
    finally:
        httpd.shutdown()
