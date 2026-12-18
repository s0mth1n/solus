"""The silence sweep's "told" flag decides whether a task is spoken for twice.

_silence_sweep speaks for a task that stopped without answering, and the only
thing stopping the next pass speaking for the same task is silence_told:{id}.
A lost write there is a duplicate he would hear and could not explain - the
same shape as the delivery claim, and the same answer: no flag, no words.
"""
import time

from solus.store import StoreOrphaned
from test_core import make_app, run

ANSWER = "The three lines are milk, eggs and butter, and bread."


def _silent(app):
    """A done task whose answer never went out."""
    tid = app.store.task_create("the list", "read it back", origin_msg=7)
    app.store.task_finish(tid, "done", ANSWER, [])
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 600, tid))
    app.store.db.commit()
    return tid


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_silent_task_is_spoken_for_once(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        _silent(app)
        run(app._silence_sweep())
        said = [t for t in _texts(app) if "milk" in t]
        assert len(said) == 1, said
        run(app._silence_sweep())
        said = [t for t in _texts(app) if "milk" in t]
        assert len(said) == 1, "the same task was spoken for twice"
    finally:
        srv.stop()


def test_a_flag_that_cannot_be_written_does_not_speak(tmp_path):
    """No flag, no words: a duplicate he cannot explain is worse than a pass
    that says nothing and leaves the row in the queue."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _silent(app)
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("silence_told:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        run(app._silence_sweep())
        assert not [t for t in _texts(app) if "milk" in t], app.tg.sent
        assert "silence_flag_unwritable" in traced, traced
        assert not app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def test_a_park_that_could_not_be_saved_is_traced(tmp_path):
    """A running row is parked before it is reported. If the park cannot be
    written the sweep says so rather than failing the whole pass."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("the list", "read it back", origin_msg=8)
        app.store.db.execute(
            "UPDATE tasks SET created=? WHERE id=?",
            (time.time() - 3600, tid))
        app.store.db.commit()
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))

        def refuse(*a, **kw):
            raise StoreOrphaned("the write did not land")

        app.store.task_finish = refuse
        run(app._silence_sweep())
        assert "silence_park_lost" in traced, traced
        # and nothing was said about a row that could not be parked: it still
        # reads running, and "interrupted" may be false
        assert not _texts(app), app.tg.sent
    finally:
        srv.stop()


def test_an_ack_claim_that_cannot_be_written_does_not_speak(tmp_path):
    """The ack claim stops the sweep and the delegating turn both speaking the
    start line. Unwritable, this caller says nothing rather than risking a
    second ack: two "On it" lines for one task is the duplicate he notices."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("the list", "read it back", origin_msg=9)
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("ack_sending:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        spoke = run(app._ack_task(tid, 9, "read it back"))
        assert spoke is False, spoke
        assert "ack_claim_unwritable" in traced, traced
        assert not [t for t in _texts(app) if "On it" in t], app.tg.sent
    finally:
        srv.stop()


def test_an_ask_delivered_that_cannot_be_written_is_traced(tmp_path):
    """The flag that folds a second worker's result into the answer already
    given. Lost, the product speaks a second message for one ask - a
    duplicate, which is the direction the read already chooses."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Notes", "Summarise", origin_msg=11)
        app.store.task_finish(tid, "done", ANSWER, [])
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("ask_delivered:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        run(app._deliver({"task_id": tid, "ok": True, "text": ANSWER,
                          "files": []}))
        assert "kv_write_lost" in traced, traced
        assert app.store.kv_get("ask_delivered:11") is None
    finally:
        srv.stop()


def _lost(tmp_path):
    import os
    p = os.path.join(str(tmp_path), "log.jsonl")
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


def test_a_bounce_that_cannot_be_recorded_does_not_start_a_second_run(
        tmp_path):
    """empty_bounce:{id} is what stops the same task being bounced into a
    second run of itself. A lost write means another worker run and possibly
    a second answer, so the bounce is skipped and the loss named."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("the list", "read it back", origin_msg=12)
        app.store.task_finish(tid, "done", "", [])
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("empty_bounce:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        before = len(app.workers)
        run(app._deliver({"task_id": tid, "ok": True, "text": "Done.",
                          "files": []}))
        assert "empty_bounce_lost" in _lost(tmp_path), _lost(tmp_path)
        assert len(app.workers) == before, "a second run was started anyway"
    finally:
        srv.stop()


def test_a_file_hold_that_cannot_be_written_is_named(tmp_path):
    """The re-run's answer carries the held files. With the hold lost, the
    answer says the file is there and it never is - so the loss is named."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("the list", "read it back", origin_msg=13)
        app.store.task_finish(tid, "done", "Done.", [])
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("files_bounce:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        assert app._kv_set("files_bounce:%d" % tid, "[]") is False
        assert "kv_write_lost" in traced, traced
    finally:
        srv.stop()
