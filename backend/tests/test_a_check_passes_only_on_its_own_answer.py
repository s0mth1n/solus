"""A check passes on the row its own post produced, not on any new sentence.

Live 12-19, on the deployed box: an install check passed at 3.4s and the pass
was a worker's sentence. The probe accepted any agent-authored row newer than
its post, so a turn that delegated the probe to a worker satisfied it - task 39,
stored done, and the check called it the box answering.

The app names the row it wrote for the check now (answer_id), and the probe
requires that row. A newer sentence in the record is somebody else's.
"""
import http.server
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stick import installcheck      # noqa: E402


class _Api:
    """A fake app: it answers a check by naming a row, and its record holds
    whatever sentences the test puts there."""

    def __init__(self, answer_id=7, rows=None):
        self.answer_id = answer_id
        self.after_post = list(rows or [])
        self.rows = []
        self.posts = []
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
                    return self._json({"ok": True, "build": "abc1234"})
                if self.path.startswith("/v1/history"):
                    return self._json({"messages": api.rows})
                return self._json({})

            def do_POST(self):              # noqa: N802 - http.server API
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                api.posts.append(self.path)
                # the record grows with what the post produced, the way a real
                # box writes the answer after it receives the check
                api.rows.extend(api.after_post)
                return self._json({"ok": True, "msg_id": 1,
                                   "answer_id": api.answer_id, "check": True})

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
        "telegram:\n  enabled: false\n  token_env: STICK_TG_TOKEN\n"
        "  allowed_users: []\n"
        "providers:\n  - name: p\n    base_url: http://127.0.0.1:1/v1\n"
        "    api_key_env: OPENROUTER_API_KEY\n    model: m\n"
        f"paths:\n  data: {data}\n"
        "limits:\n  workers: 4\n"
        f"services:\n  app_api: true\n  app_port: {port}\n", encoding="utf-8")
    return str(p)


def _fast(monkeypatch):
    monkeypatch.setattr(installcheck, "POLL", 0.02)
    monkeypatch.setattr(installcheck, "READY_S", 2.0)


def test_a_workers_sentence_does_not_pass_the_check(tmp_path, monkeypatch):
    """THE LIVE FAILURE, at the sentence level: the record holds a newer agent
    row - a worker's sentence - and the row the app named as the answer is not
    there. The check must fail and say so."""
    api = _Api(answer_id=7, rows=[{"id": 9, "role": "agent",
                                   "text": "Install check 08fc93: answered."}])
    try:
        _fast(monkeypatch)
        code, said = installcheck.evidence(_config(tmp_path, api.port),
                                           timeout=0.3)
    finally:
        api.stop()
    assert code == 1, said
    assert "no answer reached the record" in said, said


def test_the_row_the_app_named_is_the_answer(tmp_path, monkeypatch):
    api = _Api(answer_id=7, rows=[
        {"id": 7, "role": "agent",
         "text": "Install check answered by the app API."},
        {"id": 9, "role": "agent", "text": "something else entirely"}])
    try:
        _fast(monkeypatch)
        code, said = installcheck.evidence(_config(tmp_path, api.port),
                                           timeout=0.3)
    finally:
        api.stop()
    assert code == 0, said
    assert "answered by history id 7" in said, said
