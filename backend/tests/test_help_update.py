"""The /update entry says what the command does (12-16).

The catalog said "Is there a newer build, and update to it", and nothing in
solus/update.py asks anyone for a newer build: state() reads the local checkout
and the reply is the revision plus the command an update would run. Row 101 of
docs/COMPARISON.md says the same thing in as many words. The usage line also
named only `now`, while the handler takes `apply` as well.

These tests drive the real handler with state() stubbed, so the entry is
checked against the reply the command actually gives.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import update
from tests.test_core import make_app, run

STATE = {"prefix": "/opt/solus",
         "installer": "/opt/solus/deploy/install.sh",
         "managed": True, "revision": "abc1234", "branch": "main",
         "why": "", "can_run": True,
         "command": "sudo -n bash /opt/solus/deploy/install.sh --upgrade"}


def _app(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    monkeypatch.setattr(update, "state", lambda *a, **k: dict(STATE))
    asked = []

    async def _ask(task_id, command, action_key="", **k):
        asked.append(command)
        return False

    app._ask_approval = _ask
    return app, said, asked, srv


def _entry(app, name):
    return next(c for c in app._commands()["commands"] if c["name"] == name)


def test_apply_takes_the_same_path_as_now_and_the_usage_line_says_so(
        tmp_path, monkeypatch):
    app, said, asked, srv = _app(tmp_path, monkeypatch)
    try:
        run(app._command("/update", {"message_id": 1}))
        assert asked == []                   # the bare form only reports
        run(app._command("/update apply", {"message_id": 2}))
        assert asked == [STATE["command"]]   # apply reaches the card
        assert said[-1] == "Not updating. Nothing was changed."
        usage = _entry(app, "/update")["usage"]
        assert "now" in usage and "apply" in usage, usage
    finally:
        srv.stop()


def test_the_entry_does_not_promise_a_check_the_command_does_not_make(
        tmp_path, monkeypatch):
    app, said, asked, srv = _app(tmp_path, monkeypatch)
    try:
        run(app._command("/update", {"message_id": 1}))
        reply = said[-1]
        assert "Installed: abc1234 on main" in reply, reply
        assert "newer" not in reply.lower(), reply
        summary = _entry(app, "/update")["summary"]
        assert "installed" in summary.lower(), summary
        assert "newer" not in summary.lower(), summary
    finally:
        srv.stop()
