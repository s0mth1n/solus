"""Matrix and Teams either send or say why not - never a silent save.

Row 93 in docs/COMPARISON.md counts the channels the app does not have. The
cheap way to move it is two more settings entries that do nothing, which is how
a row gets counted at parity while the capability is absent. So every test here
is about the outbound half: a configured channel posts the right thing to the
right place, and an unconfigured one raises with the fields it is missing.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stick import channels
from stick.messaging import Messaging, MessagingError


def _server(reply_status=200, body=None):
    """A fake channel endpoint that records what it was sent."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def _take(self):
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n) if n else b"{}"
            seen.append({"method": self.command, "path": self.path,
                         "headers": dict(self.headers),
                         "body": json.loads(raw or b"{}")})
            data = json.dumps(body or {"event_id": "$abc", "ok": True}).encode()
            self.send_response(reply_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = _take
        do_PUT = _take

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, seen


def _store(tmp_path, platform, fields):
    (tmp_path / "messaging.json").write_text(
        json.dumps({platform: {"enabled": True, "fields": fields}}))
    return Messaging(str(tmp_path))


def test_matrix_posts_one_room_message_to_the_room_it_is_given(tmp_path):
    httpd, seen = _server()
    try:
        port = httpd.server_address[1]
        m = _store(tmp_path, "matrix", {
            "homeserver": f"http://127.0.0.1:{port}",
            "access_token": "tok-123", "room_id": "!room:example.org"})
        out = __import__("asyncio").run(
            channels.send(m, "matrix", "the list is done"))
        assert out["ok"] and out["platform"] == "matrix"
        assert len(seen) == 1, seen
        req = seen[0]
        assert req["method"] == "PUT"
        assert req["path"].startswith(
            "/_matrix/client/v3/rooms/!room:example.org/send/m.room.message/")
        assert req["headers"]["Authorization"] == "Bearer tok-123"
        assert req["body"] == {"msgtype": "m.text", "body": "the list is done"}
    finally:
        httpd.shutdown()


def test_teams_posts_the_line_to_its_webhook(tmp_path):
    httpd, seen = _server()
    try:
        port = httpd.server_address[1]
        m = _store(tmp_path, "teams", {
            "webhook_url": f"http://127.0.0.1:{port}/hook"})
        __import__("asyncio").run(channels.send(m, "teams", "shipped"))
        assert seen[0]["method"] == "POST"
        assert seen[0]["path"] == "/hook"
        assert seen[0]["body"] == {"text": "shipped"}
    finally:
        httpd.shutdown()


def test_an_unconfigured_channel_says_which_fields_are_missing(tmp_path):
    m = _store(tmp_path, "matrix", {"homeserver": "https://m.example.org"})
    with pytest.raises(MessagingError) as e:
        __import__("asyncio").run(channels.send(m, "matrix", "hello"))
    assert "access_token" in e.value.msg and "room_id" in e.value.msg
    assert e.value.status == 400


def test_a_platform_that_refuses_surfaces_its_status(tmp_path):
    httpd, _seen = _server(reply_status=500)
    try:
        port = httpd.server_address[1]
        m = _store(tmp_path, "teams", {
            "webhook_url": f"http://127.0.0.1:{port}/hook"})
        with pytest.raises(MessagingError) as e:
            __import__("asyncio").run(channels.send(m, "teams", "hello"))
        assert e.value.status == 500
        assert "teams refused the message" in e.value.msg
    finally:
        httpd.shutdown()


def test_an_unreachable_channel_fails_instead_of_hanging(tmp_path):
    # port 9 on loopback: nothing listens, and the failure must surface
    m = _store(tmp_path, "teams", {"webhook_url": "http://127.0.0.1:9/hook"})
    with pytest.raises(MessagingError) as e:
        __import__("asyncio").run(channels.send(m, "teams", "hello"))
    assert e.value.status == 502 and "could not be reached" in e.value.msg


def test_a_channel_with_no_outbound_path_is_not_claimed():
    from stick import messaging
    for pid in ("matrix", "teams"):
        assert pid in messaging.PLATFORMS, pid
    with pytest.raises(MessagingError) as e:
        __import__("asyncio").run(
            channels.send(Messaging("/tmp"), "signal", "hello"))
    assert "no outbound path" in e.value.msg
