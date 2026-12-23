"""First-run smoke test: the deploy path end to end, with a fake bot token.

Two local stubs stand in for the outside world - a Telegram Bot API and an
OpenAI-compatible model endpoint - and the real entry point runs as a child
process against them (`python -m stick <config>`), the same command systemd
runs. Then:

  * a message arrives from the allowed user id  -> the model stub answers
    -> the reply goes back out through the Telegram stub;
  * a message from a stranger arrives first and must produce nothing at all.

No real token, no provider key, no network. `python -m stick --smoke` prints
one PASS line per check and exits 0 only when every check passes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OWNER_ID = 424242
STRANGER_ID = 999999
FAKE_TOKEN = "123456789:SMOKE-not-a-real-token"
REPLY = "Stick smoke test: reply out."

CONFIG = """\
# written by `python -m stick --smoke`; throwaway
deployment: "smoke test (fake token, mocked model)"
telegram:
  enabled: true
  token_env: SOLUS_TG_TOKEN
  allowed_users: [{owner}]
  unknown_senders: silent
services:
  app_api: false
providers:
  - name: smoke
    base_url: {base_url}
    api_key_env: SOLUS_SMOKE_KEY
    model: smoke-model
    max_tokens: 512
    # A REHEARSAL IS MANY TURNS, NOT ONE (main 12-18): 8192 was below the floor
    # the rules and the tool catalogue need on the second turn, so the turn was
    # refused with "Still nothing sent: the window is still too small" and the
    # answer the rehearsal waited for never came - from a stub that had done
    # nothing wrong. One turn fit; a conversation did not.
    context: 32768
    rpm: 0
limits:
  workers: 1
  worker_process_mode: off
paths:
  data: {data_dir}
timezone: UTC
burst_debounce: 0
chain_hold: 0
web_search:
  ddgs_enabled: false
  keenable_url: ""
"""


class _Server:
    """A ThreadingHTTPServer on a loopback port, answering one handler."""

    def __init__(self, handler):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        # A STUB THAT DELIBERATELY HANGS A CONNECTION MUST NOT OUTLIVE THE RUN
        # (main 12-18). socketserver's handler threads are not daemons by
        # default, so the getUpdates that sleeps for an hour in `hang_next`
        # kept the interpreter alive at exit: every check had passed, the
        # summary was never printed, and the rehearsal looked like a hang in
        # the last check rather than a stub thread the process was waiting on.
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        # the child process is killed at the end of a run: a socket closing
        # under a reply is the test ending, not a failure
        self.httpd.handle_error = lambda *a, **k: None
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self.httpd.shutdown()


def _read_body(h) -> dict:
    n = int(h.headers.get("Content-Length") or 0)
    try:
        return json.loads(h.rfile.read(n) or b"{}") if n else {}
    except ValueError:
        return {}


def _send_json(h, payload, status=200) -> None:
    data = json.dumps(payload).encode()
    try:
        h.send_response(status)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError):
        pass                 # the agent was stopped mid-answer: expected


class TelegramStub:
    """Just enough Bot API for the long-polling client: one stranger
    message, then one from the owner, then empty polls."""

    def __init__(self, initial: bool = True):
        self.sent: list[tuple] = []       # (chat_id, text)
        self.methods: list[str] = []
        self.hangs = 0                    # polls that accepted and never
        self._hang_s = 0.0                # answered, and for how long
        self._seq = 0                     # message ids handed out so far
        self.wait_note = ""               # what a bounded wait was missing
        self._lock = threading.Lock()
        now = int(time.time())
        # initial=False starts with nothing to deliver: the rehearsal pushes
        # its own messages, so it controls the order and the count
        self._updates = [] if not initial else [
            {"update_id": 1, "message": {
                "message_id": 11, "date": now,
                "chat": {"id": STRANGER_ID, "type": "private"},
                "from": {"id": STRANGER_ID, "is_bot": False,
                         "first_name": "Stranger"},
                "text": "hello"}},
            {"update_id": 2, "message": {
                "message_id": 12, "date": now,
                "chat": {"id": OWNER_ID, "type": "private"},
                "from": {"id": OWNER_ID, "is_bot": False,
                         "first_name": "Owner"},
                "text": "ping"}},
        ]
        stub = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = _read_body(self)
                method = self.path.rsplit("/", 1)[-1]
                with stub._lock:
                    stub.methods.append(method)
                _send_json(self, {"ok": True,
                                  "result": stub._result(method, body)})

            def do_GET(self):        # getMe as a browser would hit it
                self.do_POST()

            def log_message(self, *a):
                pass

        self.srv = _Server(H)

    def hang_next(self, seconds: float | None = 0.0) -> None:
        """The next getUpdates accepts the connection and never answers.

        seconds=0 (the default) means it stays silent until the stub stops,
        which is the case the client's read timeout exists for.
        """
        with self._lock:
            # -1 is "never": 0 is falsy and would read as no hang at all
            self._hang_s = -1.0 if not seconds else float(seconds)

    def push(self, chat_id: int, text: str) -> None:
        """Deliver a message as if the owner (or a stranger) sent it.

        AN ID MUST NEVER REPEAT FOR THE LIFE OF THE STUB (main 12-18). The
        agent remembers the message ids it has seen and drops a repeat as a
        duplicate, so an id that comes round again is a message that is
        silently never answered. This used `len(self._updates) + 1` against a
        clock with ten slots a second: drain the queue between two pushes in
        the same second and both got the same id. The rehearsal drains it all
        the time, and the message pushed behind a hung poll was the one that
        lost - the agent took it, saw an id it had already claimed, and
        dropped it, so the answer the rehearsal waited 150s for could never
        come. The clock part still separates one run from the next against a
        store that outlives it; the counter separates the pushes within a run.
        """
        with self._lock:
            self._seq += 1
            ident = int(time.time()) % 100000 * 1000 + self._seq
            self._updates.append({"update_id": ident, "message": {
                "message_id": ident, "date": int(time.time()),
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": chat_id, "is_bot": False,
                         "first_name": "Owner" if chat_id == OWNER_ID
                         else "Stranger"},
                "text": text}})

    def _result(self, method: str, body: dict):
        if method == "getMe":
            return {"id": 1, "is_bot": True, "username": "solus_smoke_bot",
                    "first_name": "Stick smoke"}
        if method == "getUpdates":
            with self._lock:
                hang, self._hang_s = self._hang_s, 0.0
                if hang:
                    self.hangs += 1
            if hang:
                # accept and never answer. The server is threaded, so this
                # blocks one connection only: what it proves is that the
                # client times the request out and keeps polling instead of
                # wedging on a socket that will never speak. 0 means the
                # socket stays silent until the stub is stopped.
                time.sleep(3600.0 if hang < 0 else hang)
                return []
            with self._lock:
                out, self._updates = self._updates, []
            if not out:
                time.sleep(0.2)      # a long poll with nothing to report
            return out
        if method == "sendMessage":
            with self._lock:
                self.sent.append((body.get("chat_id"), body.get("text") or ""))
                n = len(self.sent)
            return {"message_id": 1000 + n, "date": int(time.time()),
                    "chat": {"id": body.get("chat_id"), "type": "private"},
                    "text": body.get("text") or ""}
        return {}

    @property
    def url(self) -> str:
        return self.srv.url

    def stop(self) -> None:
        self.srv.stop()


class ModelStub:
    """An OpenAI-compatible /chat/completions that always says REPLY."""

    def __init__(self, reply: str = REPLY):
        self.reply = reply
        self.requests = 0
        stub = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                _read_body(self)
                stub.requests += 1
                _send_json(self, {
                    "id": "chatcmpl-smoke", "object": "chat.completion",
                    "model": "smoke-model",
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant",
                                             "content": stub.reply}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                              "total_tokens": 2}})

            def do_GET(self):        # model-capability probes
                _send_json(self, {"data": [{"id": "smoke-model"}]})

            def log_message(self, *a):
                pass

        self.srv = _Server(H)

    @property
    def url(self) -> str:
        return self.srv.url + "/v1"

    def stop(self) -> None:
        self.srv.stop()


def _drain(stream, sink: list) -> None:
    for line in stream:
        sink.append(line.rstrip("\n"))


def run_smoke(timeout: float = 120.0) -> dict:
    """Run the whole path once. Returns {"ok", "checks", "reply", "output"}."""
    tg = TelegramStub()
    model = ModelStub()
    tmp = tempfile.mkdtemp(prefix="solus-smoke-")
    data_dir = os.path.join(tmp, "data")
    cfg_path = os.path.join(tmp, "smoke.yaml")
    with open(cfg_path, "w") as f:
        f.write(CONFIG.format(owner=OWNER_ID, base_url=model.url,
                              data_dir=data_dir))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env.update({"SOLUS_TG_TOKEN": FAKE_TOKEN,
                "SOLUS_TG_ENABLED": "1",
                "SOLUS_TG_API": tg.url,
                "SOLUS_SMOKE_KEY": "smoke-key",
                "PYTHONUNBUFFERED": "1"})
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"]
                                if env.get("PYTHONPATH") else "")
    out: list[str] = []
    reply = stranger = None
    proc = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "stick", cfg_path], cwd=root, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        threading.Thread(target=_drain, args=(proc.stdout, out),
                         daemon=True).start()
        deadline = time.time() + timeout
        while time.time() < deadline:
            with tg._lock:
                for cid, text in tg.sent:
                    if cid == OWNER_ID and REPLY.lower()[:20] in text.lower():
                        reply = text
                    if cid == STRANGER_ID:
                        stranger = text
            if reply:
                break
            if proc.poll() is not None:      # the agent died before replying
                break
            time.sleep(0.2)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        tg.stop()
        model.stop()

    joined = "\n".join(out)
    checks = {
        "process started": "solus up" in joined,
        "message in (long poll)": "getUpdates" in tg.methods,
        "model call went to the stub": model.requests > 0,
        "reply out": reply is not None,
        "stranger got nothing": stranger is None,
    }
    return {"ok": all(checks.values()), "checks": checks, "reply": reply,
            "output": joined[-4000:]}


def main() -> int:
    result = run_smoke()
    for name, passed in result["checks"].items():
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
    if result["reply"]:
        print(f"reply:     {result['reply'][:200]}")
    if not result["ok"]:
        print("--- agent output (tail) ---")
        print(result["output"])
        print("smoke test FAILED")
        return 1
    print("smoke test passed: message in, model mocked, reply out, "
          "stranger ignored")
    return 0
