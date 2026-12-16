"""The end of a turn is in the log, on every path (main 12-16).

Acceptance measured msg 154 on the live box: turn_start, a delegate, the front
turn answering, a task finished blocked, three replies - and no turn_end in
log.jsonl, with no error. The deferral machinery was fine. Two things hid it:

  * the only turn_end trace sat on the last line of _front_turn_body's body,
    and the fast_delegate branch returns before it - so the path that actually
    ran never reached it;
  * the deferred closer (_end_turn, _close_turn_if_done) emits turn_end to the
    APP SOCKET only, and _emit_app writes no trace, so a deferred end is
    invisible in the log whether it fires or not.

The suite was blind to both because every existing test replaces app._emit_app
with a list and asserts on that list. This one reads the log the way acceptance
does.
"""
import json
import os

from test_core import make_app, run


def _events(app):
    if not os.path.exists(app._log_path):
        return []
    with open(app._log_path, encoding="utf-8") as fh:
        return [json.loads(ln) for ln in fh if ln.strip()]


def test_a_delegate_turn_records_its_end_in_the_log(tmp_path):
    """The live shape: the front model calls the delegate tool and answers."""
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "Obsidian vs Notion",
                                           "brief": "compare them"})]},
        {"content": "On it."}]}
    app, srv = make_app(tmp_path, script)
    try:
        run(app.handle({"text": "compare obsidian and notion, pdf please",
                        "message_id": 11}))
        names = [e.get("event") for e in _events(app)]
        assert "turn_start" in names, names
        assert "turn_end" in names, (
            "the log has a turn_start and no turn_end: the path that ran "
            "returned before the only trace of the end")
    finally:
        srv.stop()


def test_a_deferred_end_is_in_the_log_too(tmp_path):
    """A turn held open by a running task ends when that task does, and that
    end has to be in the log, not only on the app socket."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("a job", "brief", origin_msg=77)
        app._open_turns = {}
        app._end_turn(77, 0.0)
        assert app._open_turns, "the turn did not defer"
        app.store.task_finish(tid, "blocked", "needs a card", [])
        ends = [e for e in _events(app) if e.get("event") == "turn_end"]
        assert ends, "the deferred end never reached the log"
        assert any(e.get("deferred") for e in ends), ends
    finally:
        srv.stop()
