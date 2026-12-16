"""A steer in the clothes of a keep.

"keep it to one page" amends the PDF being made. The leading "keep" claimed the
message for the memory-pin path first, nothing was pinnable, and he was told
"there was nothing stored about that to keep" while the steer was dropped: the
task ran on without it (main 12-17). The pin path still owns a keep that says
it is a memory; a bare keep while work is running goes to the steer judge.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402


def run(c):
    return asyncio.run(c)


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])

    async def yes(text, task):
        return True
    app._is_steer = yes
    tid = app.store.task_create("PDF comparing Restic and Borg", "brief")
    return app, srv, tid


def test_a_bare_keep_on_a_running_task_is_a_steer(tmp_path):
    app, srv, tid = _app(tmp_path)
    try:
        run(app.handle({"text": "keep it to one page", "message_id": 8}))
    finally:
        srv.stop()
    assert app.store.notes_take(tid) == ["keep it to one page"]
    assert (8, "👍") in app.tg.reacts
    texts = [str(b) for k, b in app.tg.sent if k == "text"]
    assert not any("nothing stored about that" in t for t in texts), texts


def test_a_keep_that_says_it_is_a_memory_is_still_a_pin(tmp_path):
    app, srv, tid = _app(tmp_path)
    try:
        run(app.handle({"text": "keep the flat deposit forever",
                        "message_id": 9}))
    finally:
        srv.stop()
    # the pin path answered, and nothing was folded into the running task
    assert app.store.notes_take(tid) == []
    texts = [str(b) for k, b in app.tg.sent if k == "text"]
    assert texts, app.tg.sent
