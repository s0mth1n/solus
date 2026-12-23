"""The egress record has to outlive the process (12-17).

The in-memory list is a bounded 200 entries per process, so every restart
erased the trail of what this box tried to reach - including a restart after a
refusal, which is the moment someone wants it. The file is in addition to that
list, not instead of it.

Ported mechanism, two peers agreeing rather than one file copied:
  - nullclaw/nullclaw src/audit/audit_log.zig: append-only JSONL, one write per
    line, the "sent" line written BEFORE the external call so a crash mid-call
    still leaves the attempt.
  - zeroclaw-labs/zeroclaw docs/security/audit-logging.md: create+append, one
    writeln! per event, size-capped rotation renaming the file to .1, .2, ...

The four properties below are the ones the owner set: it survives a restart,
the allowed line is written before the connect, a write failure never breaks
the turn, and the file cannot grow without bound.
"""
import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from stick import egress


class _Page(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):                                  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def _serve():
    srv = HTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _fetch(port):
    import asyncio
    return asyncio.run(egress.guarded_get(
        f"http://127.0.0.1:{port}/page", allowed=["127.0.0.1"], timeout=5))


def _lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def test_the_app_s_boot_is_what_points_the_record_at_the_data_dir(tmp_path):
    """THE EDGE, NOT THE FUNCTION (12-17).

    A test that calls egress.configure_log itself proves configure_log works
    and proves nothing about whether anything calls it. This one boots the app
    the way the product does and reads the path afterwards - the same lesson
    the night's other lanes paid for three times: a mechanism that is green
    and reachable from nothing.
    """
    from test_core import make_app
    egress.configure_log("")                 # nothing configured beforehand
    assert egress.log_path() == ""
    app, llm = make_app(tmp_path, [])
    try:
        assert egress.log_path() == os.path.join(str(tmp_path), "egress.jsonl"), (
            "the app booted and did not point the egress record at its data dir")
    finally:
        llm.stop()


def test_the_record_survives_a_restart(tmp_path):
    egress.configure_log(str(tmp_path))
    egress.reset()
    srv, port = _serve()
    try:
        assert _fetch(port).status_code == 200
    finally:
        srv.shutdown()
    path = egress.log_path()
    assert path.endswith("egress.jsonl")
    lines = _lines(path)
    assert lines, "nothing was written to the durable record"
    assert lines[-1]["host"] == "127.0.0.1"
    assert lines[-1]["verdict"] == "allowed"
    assert isinstance(lines[-1]["ts"], int)
    # a restart: the memory goes, the file does not
    egress.reset()
    assert egress.records() == []
    assert _lines(path), "the record did not survive the restart"


def test_the_allowed_line_is_written_before_the_connect(tmp_path):
    """nullclaw's ordering, and the reason for it: a crash mid-fetch must
    still leave the attempt."""
    egress.configure_log(str(tmp_path))
    egress.reset()
    path = egress.log_path()
    seen = []

    class Watcher(BaseHTTPRequestHandler):
        def do_GET(self):                              # noqa: N802
            seen.append([json.loads(l) for l in open(path) if l.strip()])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Watcher)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert _fetch(srv.server_address[1]).status_code == 200
    finally:
        srv.shutdown()
    assert seen, "the server was never asked"
    first = seen[0]
    assert first, "the record had nothing in it when the request arrived"
    assert first[-1]["verdict"] == "allowed"
    assert first[-1]["host"] == "127.0.0.1"


def test_a_write_failure_does_not_break_the_fetch(tmp_path):
    """A full disk must not turn into a bot that cannot fetch anything."""
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("x")
    egress.configure_log(str(blocked / "sub"))       # parent is a file
    egress.reset()
    srv, port = _serve()
    try:
        assert _fetch(port).status_code == 200       # the fetch still worked
        assert _fetch(port).status_code == 200
    finally:
        srv.shutdown()
    assert egress.stats()["log_failures"] == 1, (
        "the failure must be surfaced once, not once per call and not never")
    assert egress.records(), "the in-memory record must still be written"


def test_the_file_is_created_0600(tmp_path):
    egress.configure_log(str(tmp_path))
    egress.reset()
    srv, port = _serve()
    try:
        _fetch(port)
    finally:
        srv.shutdown()
    mode = stat.S_IMODE(os.stat(egress.log_path()).st_mode)
    assert mode == 0o600, oct(mode)


def test_rotation_keeps_the_newest_and_drops_the_oldest(tmp_path, monkeypatch):
    """Driven through guarded_get, because rotation is a property of the path
    the product takes, not of record() called by hand."""
    monkeypatch.setattr(egress, "_LOG_MAX_BYTES", 400)
    monkeypatch.setattr(egress, "_LOG_KEEP", 3)
    egress.configure_log(str(tmp_path))
    egress.reset()
    srv, port = _serve()
    try:
        for _ in range(40):
            assert _fetch(port).status_code == 200
    finally:
        srv.shutdown()
    path = egress.log_path()
    assert os.path.exists(path) and os.path.exists(path + ".1")
    assert os.path.exists(path + ".2")
    assert not os.path.exists(path + ".3"), "the oldest must be deleted"
    newest = _lines(path)
    assert newest[-1]["host"] == "127.0.0.1"
    assert newest[-1]["verdict"] == "allowed"
