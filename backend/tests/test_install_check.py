"""The install ends with evidence, not with a health line.

One real message goes out through the agent's own channel, and the turn it
starts has to reach the agent's own record as answered. These tests drive the
real code: a local Bot API stand-in, a real sqlite file with the agent's own
`turns` schema, and the same poll the install runs.
"""
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from solus import installcheck

CONFIG = """\
deployment: "test"
telegram:
  enabled: true
  token_env: INSTALL_CHECK_TOKEN
  allowed_users: [424242]
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: INSTALL_CHECK_KEY
    model: m1
paths:
  data: {data}
limits:
  workers: 1
services:
  app_api: false
"""


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTALL_CHECK_TOKEN", "123:fake")
    monkeypatch.setenv("INSTALL_CHECK_KEY", "sk-test")
    data = tmp_path / "data"
    data.mkdir()
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG.format(data=data))
    return str(p), data


class _API:
    """A Bot API stand-in: records what was sent, answers like Telegram."""

    def __init__(self, ok=True, description="", status=200):
        self.sent = []
        self.ok, self.description, self.status = ok, description, status
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):                     # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.sent.append((self.path, body))
                payload = json.dumps(
                    {"ok": outer.ok, "result": {"message_id": 1},
                     "description": outer.description}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def _turns_db(data, text, stage):
    con = sqlite3.connect(data / "solus.db")
    con.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY "
                "AUTOINCREMENT, msg_id INTEGER, chat TEXT NOT NULL, "
                "text TEXT NOT NULL, ts REAL NOT NULL, stage TEXT NOT NULL "
                "DEFAULT 'running', since_msg INTEGER)")
    con.execute("INSERT INTO turns (chat, text, ts, stage) VALUES (?,?,?,?)",
                ("424242", text, 0.0, stage))
    con.commit()
    con.close()


def test_it_sends_one_real_message_and_reads_the_agents_own_record(cfg,
                                                                   monkeypatch):
    path, data = cfg
    # the probe text is unique per run; pin it so the row we write is the row
    # the check is looking for
    monkeypatch.setattr(installcheck, "probe_text", lambda: "install check fixed")
    api = _API()
    try:
        # the agent answers: its own row for our message reaches 'answered'
        _turns_db(data, "install check fixed", "answered")
        ok, said = installcheck.evidence(path, timeout=5, api=api.url,
                                         sleep=lambda s: None)
    finally:
        api.close()
    assert ok is True, said
    assert "answered" in said, said
    # the message really went out, to the owner, through sendMessage
    assert len(api.sent) == 1, api.sent
    route, body = api.sent[0]
    assert route.endswith("/bot123:fake/sendMessage"), route
    assert body["chat_id"] == 424242
    assert body["text"] == "install check fixed"


def test_a_turn_that_never_arrives_is_a_failure_with_its_reason(cfg):
    path, data = cfg
    api = _API()
    try:
        ok, said = installcheck.evidence(path, timeout=1, api=api.url,
                                         sleep=lambda s: None)
    finally:
        api.close()
    assert ok is False, said
    assert "no turn was recorded" in said, said


def test_a_turn_that_never_finishes_says_so(cfg, monkeypatch):
    path, data = cfg
    monkeypatch.setattr(installcheck, "probe_text", lambda: "install check fixed")
    api = _API()
    try:
        # our own message, recorded, still running
        _turns_db(data, "install check fixed", "running")
        ok, said = installcheck.evidence(path, timeout=1, api=api.url,
                                         sleep=lambda s: None)
    finally:
        api.close()
    assert ok is False
    assert "never finished" in said, said


def test_a_refused_message_is_a_failure_with_the_apis_own_words(cfg):
    path, data = cfg
    api = _API(ok=False, description="Bad Request: chat not found")
    try:
        ok, said = installcheck.evidence(path, timeout=1, api=api.url,
                                         sleep=lambda s: None)
    finally:
        api.close()
    assert ok is False, said
    assert "chat not found" in said, said


def test_a_bad_token_carries_the_apis_description(cfg):
    """Telegram answers a bad token with 401 and a description in the body.
    The sentence has to carry it: a status code alone sends someone to the
    wrong place, and this is the case that matters most on his box."""
    path, data = cfg
    api = _API(ok=False, status=401,
               description="Unauthorized: invalid token")
    try:
        ok, said = installcheck.evidence(path, timeout=1, api=api.url,
                                         sleep=lambda s: None)
    finally:
        api.close()
    assert ok is False, said
    assert "401" in said, said
    assert "invalid token" in said, said


def test_no_token_is_said_plainly(cfg, monkeypatch):
    path, data = cfg
    monkeypatch.delenv("INSTALL_CHECK_TOKEN", raising=False)
    ok, said = installcheck.evidence(path, timeout=1, sleep=lambda s: None)
    assert ok is False, said
    assert "no bot token" in said, said


def test_another_turn_being_answered_is_not_our_evidence(cfg):
    """The record holds many turns. Only the row for OUR message counts."""
    path, data = cfg
    api = _API()
    try:
        _turns_db(data, "some other message he sent earlier", "answered")
        ok, said = installcheck.evidence(path, timeout=1, api=api.url,
                                         sleep=lambda s: None)
    finally:
        api.close()
    assert ok is False, said
    assert "no turn was recorded" in said, said


def test_the_install_runs_it_only_when_a_channel_can_reach_the_agent():
    """The step exists, and it is not run for a box whose channel is not
    reachable: that box is his token to fix, and the install already says so."""
    script = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "..", "deploy", "install.sh")
    text = open(script).read()
    assert "-m solus --install-check" in text, text[-400:]
    call = text.index("-m solus --install-check")
    guard = text.rindex('status:    ok', 0, call)
    assert call - guard < 400, "the check is not behind the channel guard"
