"""A tool's arguments are redacted before they reach the audit table (12-16).

The model only ever holds a placeholder, so nothing has landed here through
it. But a person can type a secret into a command line - that is exactly what
a shell tool is for - and the audit row stores the first 120 characters of the
arguments. That row lives on disk and goes out in every backup, which is the
one place a value could still be written verbatim.

_trace_tool already redacted both sides for the trace; the audit call was the
one that did not.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run

KEY = "gsk_" + "a" * 32


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _audit_detail(app, action):
    rows = app.store.db.execute(
        "SELECT detail FROM audit WHERE action=? ORDER BY id DESC LIMIT 1",
        (action,)).fetchall()
    return rows[0]["detail"] if rows else ""


def test_a_secret_in_a_tool_argument_never_reaches_the_audit_row(tmp_path):
    app, srv = _app(tmp_path)
    try:
        call = {"function": {"name": "no_such_tool",
                             "arguments": json.dumps({"command": KEY})}}
        run(app._front_tool(call))
        detail = _audit_detail(app, "no_such_tool")
        assert detail, "the audit row is the subject of this test"
        assert KEY not in detail, detail
    finally:
        srv.stop()


def test_the_audit_row_still_says_what_was_asked(tmp_path):
    """Redaction must not gut the record: the tool name and the shape of the
    call are still there for a person reading it."""
    app, srv = _app(tmp_path)
    try:
        call = {"function": {"name": "no_such_tool",
                             "arguments": json.dumps({"command": "ls -la"})}}
        run(app._front_tool(call))
        detail = _audit_detail(app, "no_such_tool")
        assert "ls -la" in detail, detail
    finally:
        srv.stop()
