"""The install's own check must not fail a box that is still warming (12-18).

Measured on the box right after a restart: "the message was posted through its
own handler and no answer reached the record in 60s (msg_id 1): the turn did
not finish". The operator then posted a real message minutes later and got an
answer in about two seconds. The box was fine; the check had given up while the
app was warming, and a check that cries wolf after every restart gets ignored -
after which it is not a check.

So it now waits for the app to report ready before it posts, posts at most
twice, and says what it waited for and how long each part took.
"""
import http.server
import json
import os
import threading

from stick import installcheck


class _Api:
    """An app that warms up: health is not ok for the first few calls, and the
    first posted message's turn never finishes; the second one is answered."""

    def __init__(self, warm_calls=3):
        self.health_calls = 0
        self.warm_calls = warm_calls
        self.posts = []
        self.answered = []
        api = self

        class _H(http.server.BaseHTTPRequestHandler):
            def _json(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):               # noqa: N802 - http.server API
                if self.path.startswith("/v1/health"):
                    api.health_calls += 1
                    return self._json({"ok": api.health_calls > api.warm_calls,
                                       "build": "abc1234"})
                if self.path.startswith("/v1/history"):
                    return self._json({"messages": api.answered})
                return self._json({})

            def do_POST(self):              # noqa: N802 - http.server API
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                api.posts.append(self.path)
                ident = len(api.posts)
                # the FIRST posted turn never finishes; the second is answered
                if ident >= 2:
                    api.answered.append({"id": ident, "role": "agent",
                                         "text": "answered"})
                return self._json({"ok": True, "msg_id": ident})

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _config(tmp_path, port):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "app_token").write_text("tok-123", encoding="utf-8")
    p = tmp_path / "config.yaml"
    p.write_text(
        "deployment: x\n"
        "telegram:\n  enabled: false\n  token_env: SOLUS_TG_TOKEN\n"
        "  allowed_users: []\n"
        "providers:\n  - name: p\n    base_url: http://127.0.0.1:1/v1\n"
        "    api_key_env: OPENROUTER_API_KEY\n    model: m\n"
        f"paths:\n  data: {data}\n"
        "limits:\n  workers: 4\n"
        f"services:\n  app_api: true\n  app_port: {port}\n", encoding="utf-8")
    return str(p)


#: one attempt's wait, passed in rather than patched: `evidence`'s `timeout`
#: default is bound when the function is defined, so patching the module
#: constant would leave the real 60s in place - which is how this test first
#: spent a minute per attempt.
ATTEMPT_S = 0.3


def _fast(monkeypatch, tries=None):
    monkeypatch.setattr(installcheck, "POLL", 0.02)
    monkeypatch.setattr(installcheck, "READY_S", 2.0)
    if tries is not None:
        monkeypatch.setattr(installcheck, "TRIES", tries)


def test_a_warming_app_is_waited_for_and_the_second_post_answers(
        tmp_path, monkeypatch):
    api = _Api()
    try:
        _fast(monkeypatch)
        code, said = installcheck.evidence(_config(tmp_path, api.port),
                                          timeout=ATTEMPT_S)
    finally:
        api.stop()
    assert code == 0, said
    assert len(api.posts) == 2, api.posts          # the first turn never finished
    assert "posted 2 times" in said, said
    assert "reported ready after" in said, said
    assert "nothing was sent to him" in said, said


def test_one_post_is_not_enough_and_the_failure_says_what_it_waited_for(
        tmp_path, monkeypatch):
    """The red case, kept: with the retry removed the same warming box is
    reported as a failed install, which is the sentence the operator saw."""
    api = _Api()
    try:
        _fast(monkeypatch, tries=1)
        code, said = installcheck.evidence(_config(tmp_path, api.port),
                                          timeout=ATTEMPT_S)
    finally:
        api.stop()
    assert code == 1, said
    assert "across 1 post(s)" in said, said
    assert "the turn did not finish" in said, said
    assert "reported ready after" in said, said
