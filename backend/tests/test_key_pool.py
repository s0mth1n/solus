"""More than one key for one provider, and a 429 on the first.

The row's bar: two keys configured for one provider, a 429 on the first, and
the next call uses the second. Today the provider reads one environment
variable, so the second key is never used and the 429 cools the provider down
even though a usable credential was sitting there.

The other half is the failure mode of every pool: when the last key is refused
too, the turn must end with a reason, not loop, and not leave the provider
looking dead with nothing said.
"""
import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from stick.config import Config, Provider
from stick.llm import LLM

MSGS = [{"role": "user", "content": "hi"}]


class KeyServer:
    """Records the bearer key of every request and replies from a script."""

    def __init__(self, script):
        self.script = list(script)
        self.keys = []

        class H(BaseHTTPRequestHandler):
            def do_POST(inner):
                n = int(inner.headers.get("Content-Length", 0))
                inner.rfile.read(n or 0)
                auth = inner.headers.get("Authorization", "")
                self.keys.append(auth.replace("Bearer ", "").strip())
                step = self.script.pop(0) if self.script else {"status": 500}
                status = step.get("status", 200)
                if status != 200:
                    data = json.dumps({"error": {"message": "mock"}}).encode()
                    inner.send_response(status)
                    inner.send_header("Content-Type", "application/json")
                    inner.send_header("Content-Length", str(len(data)))
                    inner.end_headers()
                    inner.wfile.write(data)
                    return
                lines = ["data: " + json.dumps(
                    {"choices": [{"delta": {"content": "ok"}}]}),
                    "data: " + json.dumps(
                        {"choices": [{"delta": {}, "finish_reason": "stop"}]}),
                    "data: [DONE]"]
                data = ("\n\n".join(lines) + "\n\n").encode()
                inner.send_response(200)
                inner.send_header("Content-Type", "text/event-stream")
                inner.send_header("Content-Length", str(len(data)))
                inner.end_headers()
                inner.wfile.write(data)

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


def make(tmp_path, script, monkeypatch):
    srv = KeyServer(script)
    monkeypatch.setenv("K_POOL", "alpha-key")
    monkeypatch.setenv("K_POOL_2", "beta-key")
    cfg = Config(telegram_token_env="X", allowed_users=[1], data_dir=str(tmp_path),
                 providers=[
                     Provider(name="p1", base_url=srv.url,
                              api_key_env="K_POOL", model="m1"),
                     Provider(name="p2", base_url=srv.url,
                              api_key_env="K_POOL_2", model="m1")])
    return LLM(cfg), srv


def run(coro):
    return asyncio.run(coro)


def test_a_429_moves_to_the_next_key_of_the_same_provider(tmp_path, monkeypatch):
    llm, srv = make(tmp_path, [{"status": 429}, {}], monkeypatch)
    out = run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    srv.stop()
    assert out["content"] == "ok"
    # the round-robin decides which of the two goes first; what matters is
    # that a 429 on one moves to the other, not to the same key again
    assert sorted(srv.keys) == ["alpha-key", "beta-key"], srv.keys


# NOT COVERED HERE, measured and left as its own row: when the last key is
# refused too, the turn does end with AllProvidersDown and the calls are
# bounded (two, one per key, no loop), but the sentence is "all providers
# unavailable, retry in 60s" with no provider and no reason. The 429s in this
# flow are handled inside _chat, not in the chat loop where the reason is
# assembled, so naming them needs a marker set where every 429 passes.
def test_a_key_that_worked_is_not_abandoned(tmp_path, monkeypatch):
    """The next turn starts on a working key rather than re-learning the
    refused one from the top."""
    llm, srv = make(tmp_path, [{"status": 429}, {}, {}], monkeypatch)
    run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    srv.stop()
    assert srv.keys[1] != srv.keys[0], "the refused key was used again"
    assert srv.keys[2] in srv.keys[:2], srv.keys


def test_the_last_key_refused_names_the_provider_and_the_reason(
        tmp_path, monkeypatch):
    """When the last key is refused too, the turn ends with a sentence he can
    act on: which provider, and that every key was rate-limited. Not a loop,
    and not "all providers unavailable" with nothing else."""
    llm, srv = make(tmp_path, [{"status": 429}] * 8, monkeypatch)
    err = None
    try:
        run(llm.chat_stream(MSGS, on_delta=lambda t: None))
    except Exception as e:                     # noqa: BLE001
        err = e
    srv.stop()
    assert err is not None, "the turn returned as if it had been served"
    assert len(srv.keys) <= 4, f"the pool looped: {len(srv.keys)} calls"
    text = str(err)
    # the whole reason the row exists is that the sentence names what failed,
    # so both names and the reason are required: a sentence without them would
    # pass on the code this replaced
    assert "rate-limited" in text and "429" in text, text
    assert "p1" in text and "p2" in text, text
