"""A plain message that arrives while a task runs is understood, not commanded.

The owner's rule (19 Dec): stick should behave like a good assistant - no
/steer, /btw or /busy. A message sent while work runs is one of four things,
and stick works out which from his words alone:

- a side question: answered now, and the running task is left alone;
- a correction: folded into the running task, which keeps going;
- a new piece of work: its own task, not a note on the running one;
- a stop: the running task stops, and he is told.

Every case answers him in some way - words, or the steering reaction - and
none goes silent. Each one drives app.handle with an ordinary message.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402


def run(c):
    return asyncio.run(c)


TITLE = "PDF comparing Restic and Borg"


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _running(app, tid):
    return app.store.task_get(tid)["status"] == "running"


def test_a_side_question_is_answered_and_the_task_is_left_alone(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "391."}])
    tid = app.store.task_create(TITLE, "brief")
    try:
        run(app.handle({"text": "what's 17 times 23?", "message_id": 5}))
    finally:
        srv.stop()
    assert app.store.notes_take(tid) == []
    assert any("391" in t for t in _texts(app)), app.tg.sent
    assert _running(app, tid)


def test_a_correction_is_folded_into_the_running_task(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "AMEND"}])
    tid = app.store.task_create(TITLE, "brief")
    try:
        run(app.handle({"text": "actually make it two pages, not one",
                        "message_id": 6}))
    finally:
        srv.stop()
    assert app.store.notes_take(tid) == ["actually make it two pages, not one"]
    assert (6, "👍") in app.tg.reacts       # he sees it landed
    assert _running(app, tid)


def test_new_work_becomes_its_own_task(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("delegate_task", {"title": "Weekend shopping list",
                                           "brief": "a shopping list file"})]},
        {"content": "On it."}], "worker": [
        {"delay": 5, "content": "list.txt written. STATUS: DONE"}]})
    tid = app.store.task_create(TITLE, "brief")
    try:
        run(app.handle({"text": "make me a shopping list file for the weekend",
                        "message_id": 7}))
    finally:
        srv.stop()
    assert app.store.notes_take(tid) == []
    others = [r for r in app.store.tasks() if r["id"] != tid]
    assert len(others) == 1 and "shopping" in others[0]["title"].lower(), \
        [r["title"] for r in app.store.tasks()]
    assert _texts(app) or app.tg.reacts, app.tg.sent


def test_a_plain_stop_stops_the_running_task_and_says_so(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create(TITLE, "brief")
    try:
        run(app.handle({"text": "never mind, stop that", "message_id": 8}))
    finally:
        srv.stop()
    assert not _running(app, tid), app.store.task_get(tid)["status"]
    assert _texts(app), app.tg.sent


def test_a_stop_in_other_words_stops_it_too(tmp_path):
    """"never mind" and "stop" are caught by two different readers; each
    plain phrasing is pinned on its own."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create(TITLE, "brief")
    try:
        run(app.handle({"text": "ok stop working on that", "message_id": 9}))
    finally:
        srv.stop()
    assert not _running(app, tid), app.store.task_get(tid)["status"]
    assert _texts(app), app.tg.sent
