"""A compound keep carries its second half (main 12-17).

"keep the flat deposit forever and make it one page" is two instructions: a pin
and an amendment to the running task. The keep clause claimed the whole
sentence, so the amendment was answered with "there was nothing stored about
that to keep" and the task ran on without it.

The seam: the pin half answers exactly as before, the remainder goes to the
running task when the judge says it amends it, and nothing becomes a note when
nothing is running.

The judge here is the real one, scripted to answer AMEND with content - not a
stub - so the path is closed end to end without a live model (gate 7, 12-17).
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402

COMPOUND = "keep the flat deposit forever and make it one page"


def run(c):
    return asyncio.run(c)


def _app(tmp_path, script, task=True):
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("PDF comparing Restic and Borg", "brief") \
        if task else None
    return app, srv, tid


def _notes(app):
    return [tuple(r) for r in app.store.db.execute(
        "SELECT task_id, text FROM task_notes")]


def test_the_pin_half_answers_and_the_amendment_reaches_the_task(tmp_path):
    app, srv, tid = _app(tmp_path, [{"content": "AMEND"}])
    try:
        run(app.handle({"text": COMPOUND, "message_id": 8}))
    finally:
        srv.stop()
    # the amendment is a note on the running task, not a lost half
    assert app.store.notes_take(tid) == ["make it one page"]
    assert (8, "👍") in app.tg.reacts
    # and the keep half still answered
    texts = [str(b) for k, b in app.tg.sent if k == "text"]
    assert any("keep" in t.lower() for t in texts), texts


def test_a_pinnable_half_is_pinned_as_well_as_carried(tmp_path):
    """Both halves: the pin lands on the row it was about, and the amendment
    lands on the task."""
    app, srv, tid = _app(tmp_path, [{"content": "AMEND"}])
    app.store.remember("fact", "the flat deposit is 2000",
                       source="chat", trust="owner")
    try:
        run(app.handle({"text": COMPOUND, "message_id": 9}))
    finally:
        srv.stop()
    pinned = [r[0] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE pinned=1")]
    assert any("deposit" in t.lower() for t in pinned), pinned
    assert app.store.notes_take(tid) == ["make it one page"]


def test_with_nothing_running_the_remainder_is_not_a_note(tmp_path):
    """Nothing is running, so the remainder is not an amendment to anything:
    it must not become a note, and it must not even be put to the judge - a
    judge call with no task to steer is a model call that can only go wrong."""
    app, srv, tid = _app(tmp_path, [{"content": "AMEND"}], task=False)
    try:
        run(app.handle({"text": COMPOUND, "message_id": 10}))
        asked = len(srv.requests)
    finally:
        srv.stop()
    assert _notes(app) == [], _notes(app)
    assert asked == 0, srv.requests


def test_the_bare_keep_still_reaches_a_real_judge(tmp_path):
    """The other branch's seam, driven with the real judge rather than a stub:
    "keep it to one page" reaches it and the note lands."""
    app, srv, tid = _app(tmp_path, [{"content": "AMEND"}])
    try:
        run(app.handle({"text": "keep it to one page", "message_id": 11}))
    finally:
        srv.stop()
    assert app.store.notes_take(tid) == ["keep it to one page"]


def test_the_fall_to_steer_is_traced_once(tmp_path):
    """The plain-command path runs twice for one message; the trace fired
    twice and the effect happened once (gate 7, 12-17)."""
    app, srv, tid = _app(tmp_path, [{"content": "AMEND"}])
    lines = []
    orig = app.trace

    def trace(event, **kw):
        if event == "keep_falls_to_steer":
            lines.append(event)
        return orig(event, **kw)
    app.trace = trace
    try:
        run(app.handle({"text": "keep it to one page", "message_id": 12}))
    finally:
        srv.stop()
    assert len(lines) == 1, lines
