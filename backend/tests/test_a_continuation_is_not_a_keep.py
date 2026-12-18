"""A continuation is not a keep, and a pending offer wins.

"okay keep working" is him saying yes to the question he was asked, or telling
the running work to carry on. It is never a fact to pin: there is nothing in it
to keep. The pin cue claimed it (its optional prefix ate the leading "okay" and
then matched "keep"), so the answer was "There was nothing stored about that to
keep" - a request to carry on met with a sentence about memory - and the
offered task was never restarted (main 12-17).
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402, turns_called
from solus.agent import CHAT_SESSION, _CONTINUATION, _PIN_CUE  # noqa: E402
from test_core import turns_called  # noqa: E402


def run(c):
    return asyncio.run(c)


def _notes(app):
    return [tuple(r) for r in app.store.db.execute(
        "SELECT task_id, text FROM task_notes")]


def _monsoon(app):
    return sum("monsoon" in t["title"].lower() for t in app.store.tasks())


def test_a_continuation_is_not_a_pin():
    for text in ("keep working", "keep going", "keep at it", "keep it up",
                 "okay keep working", "ok keep going", "please carry on"):
        assert not _PIN_CUE.search(text), text
    # and the real keeps are untouched
    for text in ("keep the deposit", "keep this", "keep it to one page",
                 "keep the flat deposit forever"):
        assert _PIN_CUE.search(text), text


def test_a_continuation_is_recognised_after_a_yes():
    for text in ("keep working", "okay keep working", "yes keep going",
                 "alright carry on", "ok continue"):
        assert _CONTINUATION.match(text), text


def test_a_continuation_with_work_running_is_an_acknowledgement(tmp_path):
    """No note: "okay keep working" in front of the worker is an instruction it
    cannot act on. No message either - the work is already running."""
    app, srv = make_app(tmp_path, {"front": [{"content": "AMEND"}] * 3,
                                  "worker": [{"content": "done"}] * 3})
    tid = app.store.task_create("One-page monsoon history PDF", "brief", 1)
    try:
        run(app.handle({"text": "okay keep working", "message_id": 900}))
        run(asyncio.sleep(0.3))
    finally:
        # the front door decides this turn before the model: the scripted
        # front lane is never entered (scripts/script_inventory.py)
        assert turns_called(srv) == {}, turns_called(srv)
        srv.stop()
    assert _notes(app) == [], _notes(app)
    assert (900, "👍") in app.tg.reacts, app.tg.reacts
    assert [b for k, b in app.tg.sent if k == "text"] == [], app.tg.sent


def test_a_pending_offer_wins_over_a_running_task(tmp_path):
    """The collision: an offer is waiting AND something else is running. He is
    looking at the offer, so his yes answers it - and the running task gets no
    note."""
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 3,
                                   "worker": [{"content": "done"}] * 4})
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))
    app.store.add_message(CHAT_SESSION, "assistant",
                          'I restarted before I started: "write a one-page '
                          "history of the monsoon\". Say the word and I will "
                          "start it.")
    running = app.store.task_create("A different job entirely", "brief", 2)
    try:
        run(app.handle({"text": "okay keep working", "message_id": 901}))
        run(asyncio.sleep(0.4))
    finally:
        srv.stop()
    assert _monsoon(app) == 2, [t["title"] for t in app.store.tasks()]
    assert _notes(app) == [], _notes(app)


def test_with_nothing_running_a_continuation_is_not_a_rule(tmp_path):
    """It was stored as a STANDING RULE - "keep working" in force on every
    later turn - which is worse than the useless sentence it replaced, because
    it wrote something (gate 6, 12-17)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 3,
                                   "worker": [{"content": "done"}] * 3})
    try:
        run(app.handle({"text": "keep working", "message_id": 902}))
    finally:
        # the front door decides this turn before the model: the scripted
        # front lane is never entered (scripts/script_inventory.py)
        assert turns_called(srv) == {}, turns_called(srv)
        srv.stop()
    rules = [r["text"] for r in app.store.constraints()]
    assert rules == [], rules
    texts = [str(b) for k, b in app.tg.sent if k == "text"]
    assert any("nothing is running" in t.lower() for t in texts), texts


def test_with_nothing_running_a_pending_offer_still_wins(tmp_path):
    """The offer is the question; "okay keep working" is the answer to it. The
    nothing-running branch must not answer "nothing is running" over the top
    of a question he was asked (gate 6, 12-17)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 3,
                                   "worker": [{"content": "done"}] * 4})
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))
    app.store.add_message(CHAT_SESSION, "assistant",
                          'I restarted before I started: "write a one-page '
                          "history of the monsoon\". Say the word and I will "
                          "start it.")
    try:
        run(app.handle({"text": "okay keep working", "message_id": 903}))
        run(asyncio.sleep(0.4))
    finally:
        srv.stop()
    assert _monsoon(app) == 2, [t["title"] for t in app.store.tasks()]
    texts = [str(b) for k, b in app.tg.sent if k == "text"]
    assert not any("nothing is running" in t.lower() for t in texts), texts
