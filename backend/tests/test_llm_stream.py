"""LLM streaming: SSE chunks become one message, deltas fire in order."""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from solus.config import Config, Provider
from solus.llm import LLM, AllProvidersDown


class SSEServer:
    """Serves scripted SSE /chat/completions responses in order. A step is
    {"status": int} or {"chunks": [str], "tool_chunks": [dict],
    "finish": str, "usage": dict}."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

        class H(BaseHTTPRequestHandler):
            def do_POST(inner_self):
                n = int(inner_self.headers.get("Content-Length", 0))
                body = json.loads(inner_self.rfile.read(n) or b"{}")
                self.requests.append(body)
                step = self.script.pop(0) if self.script else {"chunks": ["?"]}
                status = step.get("status", 200)
                if status != 200:
                    data = json.dumps(
                        {"error": {"message": f"mock {status}"}}).encode()
                    inner_self.send_response(status)
                    inner_self.send_header("Content-Type", "application/json")
                    inner_self.send_header("Content-Length", str(len(data)))
                    inner_self.end_headers()
                    inner_self.wfile.write(data)
                    return
                lines = []
                for ch in step.get("chunks", []):
                    lines.append("data: " + json.dumps(
                        {"choices": [{"delta": {"content": ch}}]}))
                for tc in step.get("tool_chunks", []):
                    lines.append("data: " + json.dumps(
                        {"choices": [{"delta": {"tool_calls": [tc]}}]}))
                last = {"choices": [{"delta": {},
                                     "finish_reason": step.get("finish", "stop")}]}
                if step.get("usage"):
                    last["usage"] = step["usage"]
                lines.append("data: " + json.dumps(last))
                lines.append("data: [DONE]")
                data = ("\n\n".join(lines) + "\n\n").encode()
                inner_self.send_response(200)
                inner_self.send_header("Content-Type", "text/event-stream")
                inner_self.send_header("Content-Length", str(len(data)))
                inner_self.end_headers()
                inner_self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self):
        self.httpd.shutdown()


def make_llm(tmp_path, script, two=False):
    srv = SSEServer(script)
    provs = [Provider(name="p1", base_url=srv.url, api_key_env="K_STREAM",
                      model="m1", keyless=True)]
    if two:
        provs.append(Provider(name="p2", base_url=srv.url,
                              api_key_env="K_STREAM", model="m2",
                              keyless=True))
    cfg = Config(telegram_token_env="X", allowed_users=[1], providers=provs,
                 data_dir=str(tmp_path))
    return LLM(cfg), srv


def run(coro):
    return asyncio.run(coro)


MSGS = [{"role": "user", "content": "hi"}]


def test_stream_content_and_deltas(tmp_path):
    llm, srv = make_llm(tmp_path, [
        {"chunks": ["Hello", ", ", "world"], "usage": {"total_tokens": 9}}])
    seen = []
    out = run(llm.chat_stream(MSGS, on_delta=seen.append))
    assert out["content"] == "Hello, world"
    assert seen == ["Hello", ", ", "world"]
    assert out["usage"] == {"total_tokens": 9}
    assert out["truncated"] is False
    assert srv.requests[0]["stream"] is True
    srv.stop()


def test_stream_tool_calls_assembled(tmp_path):
    llm, srv = make_llm(tmp_path, [{
        "tool_chunks": [
            {"index": 0, "id": "call_1", "type": "function",
             "function": {"name": "sh", "arguments": "{\"cmd\":"}},
            {"index": 0,
             "function": {"arguments": " \"ls\"}"}},
        ]}])
    seen = []
    out = run(llm.chat_stream(MSGS, on_delta=seen.append))
    assert seen == []
    assert out["tool_calls"] == [
        {"id": "call_1", "type": "function",
         "function": {"name": "sh", "arguments": "{\"cmd\": \"ls\"}"}}]
    srv.stop()


def test_stream_failover_after_429(tmp_path):
    # THE OLD SHAPE OF THIS TEST had p1 429 twice (the hit plus one bounded
    # same-model retry) and p2 stream. That pinned the fallback-list rule.
    # Since 2cf2cf5 the keys are a pool: a 429 in a pool goes straight to the
    # next key, because that answers sooner than a 2-5s retry, so the bounded
    # retry is kept for the single-provider case only (see the test below).
    llm, srv = make_llm(tmp_path, [
        {"status": 429},
        {"chunks": ["back", " up"]},
    ], two=True)
    seen = []
    out = run(llm.chat_stream(MSGS, on_delta=seen.append))
    assert out["content"] == "back up"
    assert seen == ["back", " up"]
    assert llm.last_served == "p2"
    srv.stop()


def test_a_lone_provider_takes_its_bounded_429_retry(tmp_path):
    # the other half of the rule: with nowhere else to go, one 429 is retried
    # in place before any cooldown, so a single transient error does not cost
    # the only provider the turn
    llm, srv = make_llm(tmp_path, [
        {"status": 429}, {"chunks": ["back", " up"]},
    ], two=False)
    out = run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    assert out["content"] == "back up"
    assert not llm._down_until, llm._down_until
    srv.stop()


def test_stream_empty_completion_walks_chain(tmp_path):
    llm, srv = make_llm(tmp_path, [
        {"chunks": []}, {"chunks": []},     # p1: empty, then boosted retry empty
        {"chunks": []}, {"chunks": []},     # p2 same
    ], two=True)
    # TWO EMPTIES IN A ROW IS A FAILED ANSWER, NOT AN EMPTY REPLY (main
    # 12-17): this used to return {"content": "", "empty": True}, a success
    # shape carrying a key nothing in the tree reads, so the turn was handed
    # nothing and said nothing. It ends the ladder the way every other
    # failure does.
    with pytest.raises(AllProvidersDown):
        run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    srv.stop()


def test_stream_server_error_raises_all_down(tmp_path):
    llm, srv = make_llm(tmp_path, [{"status": 503}, {"status": 503}])
    with pytest.raises(AllProvidersDown):
        run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    srv.stop()


def test_plain_chat_does_not_stream(tmp_path):
    # the non-streaming path still posts a plain request
    srv = SSEServer([])
    # answer a plain JSON completion when stream is absent
    def do_plain():
        class H(__import__("http.server", fromlist=["BaseHTTPRequestHandler"]).BaseHTTPRequestHandler):
            def do_POST(inner_self):
                n = int(inner_self.headers.get("Content-Length", 0))
                body = json.loads(inner_self.rfile.read(n) or b"{}")
                assert "stream" not in body
                data = json.dumps({"choices": [{"message": {
                    "content": "plain ok", "role": "assistant"},
                    "finish_reason": "stop"}]}).encode()
                inner_self.send_response(200)
                inner_self.send_header("Content-Type", "application/json")
                inner_self.send_header("Content-Length", str(len(data)))
                inner_self.end_headers()
                inner_self.wfile.write(data)

            def log_message(self, *a):
                pass
        srv.httpd.RequestHandlerClass = H
        from http.server import ThreadingHTTPServer
        import threading
        srv.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.port = srv.httpd.server_address[1]
        threading.Thread(target=srv.httpd.serve_forever, daemon=True).start()
    srv.stop()
    do_plain()
    provs = [Provider(name="p1", base_url=srv.url, api_key_env="K_STREAM",
                      model="m1", keyless=True)]
    cfg = Config(telegram_token_env="X", allowed_users=[1], providers=provs,
                 data_dir=str(tmp_path))
    llm = LLM(cfg)
    out = run(llm.chat(MSGS))
    assert out["content"] == "plain ok"
    srv.stop()


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K_STREAM']:
        monkeypatch.setenv(_v, "test-key")
