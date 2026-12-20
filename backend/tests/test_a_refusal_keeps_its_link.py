"""A refusal that carries a link puts the link in the chat.

A delete that cannot be undone is refused with the page that lets him set up
the code, and the page's link is the only way through. Measured on a live run
(issue #54): the link stayed inside the worker's tool result while the chat
said "That one failed: no file was produced. Say the word and I'll try it
again." - so he was told the delete failed and given nothing to do about it.

The refusal's own sentence is appended, never rewritten: it already says what
the link is for, and a message that has a link of its own is left alone.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402

def _denial_line(text):
    """Imported here, not at module level: with the guard gone the test has
    to fail, not the whole file fail to collect."""
    from solus.agent import _denial_link_line
    return _denial_link_line(text)

LINK = "https://solus.example/f/AbCdEf1234567890"
DENIAL = ("denied: this deletes something that cannot be brought back, and I "
          "ask for a code from your authenticator before that. No "
          "authenticator is set up yet. Set one up here, it takes a minute: "
          + LINK)


def test_the_line_of_a_denial_that_carries_a_link_is_found():
    line = _denial_line(DENIAL)
    assert line and LINK in line
    assert line.startswith("Set one up here")


def test_a_refusal_with_no_link_yields_nothing():
    assert _denial_line(
        "denied: this command could destroy the device or its data.") == ""


def test_a_tool_result_that_is_not_a_denial_yields_nothing():
    assert _denial_line(
        "exit 1\nrm: cannot remove '/root/x': Permission denied") == ""


def test_a_worker_whose_delete_was_refused_sends_him_the_link(tmp_path):
    """End to end through the worker: the report he reads carries the link."""
    script = {"front": [],
              "worker": [{"tool_calls": [("shell", {
                  "command": "rm -rf out/old-notes"})]},
                  {"content": "done"}]}
    app, srv = make_app(tmp_path, script)
    app._factor_for = lambda text: (True, DENIAL)
    tid = app.store.task_create("delete the old notes",
                                "delete the old notes in out/old-notes")
    try:
        asyncio.run(app._worker_run(tid, "delete the old notes",
                                    "delete the old notes in out/old-notes"))
    finally:
        srv.stop()
    texts = [str(b) for k, b in app.tg.sent if k == "text"]
    assert texts, "nothing was sent"
    assert any(LINK in t for t in texts), texts
