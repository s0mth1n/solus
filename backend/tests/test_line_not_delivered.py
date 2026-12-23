"""A task is not marked delivered on a line that never went out (main 12-17).

The sweep only speaks for tasks that are still open, so a send that returned
nothing and was marked delivered closed the one row that would have made it
speak again. _went_ok is what the guards ask, because 0 from an id-less
transport is a line the app took: only a transport that reports ids and
returned none has sent nothing.
"""
import asyncio
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from stick.agent import Stick, CHAT_SESSION  # noqa: E402


def _rows(app, text):
    return app.store.db.execute(
        "SELECT id FROM messages WHERE session=? AND role='assistant'"
        " AND content=?", (CHAT_SESSION, text)).fetchall()


def _delivered(app, tid):
    return app.store.db.execute(
        "SELECT delivered FROM tasks WHERE id=?", (tid,)).fetchone()[0]


def test_an_edit_end_that_never_went_out_writes_no_row_and_marks_nothing(
        tmp_path):
    """The site sends before it records, so the row and the mark both follow
    the send. On a refused send neither may happen."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        tid = app.store.task_create("edit a copy", "change one line")
        text = "The copy came back identical to the original."

        async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
            return None

        app.tg.send = _refuse
        await app._say_edit_end({"task_id": tid}, {}, text, "done")
        assert not _rows(app, text), "a row was written for a line that never went out"
        assert not _delivered(app, tid), "the task was marked on an unsent line"

        # the control: the same call on a transport that answers does both
        app.tg.send = type(app.tg).send.__get__(app.tg, type(app.tg))
        await app._say_edit_end({"task_id": tid}, {}, text, "done")
        assert _rows(app, text), "a line that went out left no row"
        assert _delivered(app, tid), "a line that went out did not mark the task"
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()


def test_no_task_is_marked_delivered_after_a_send_nobody_checked():
    """The five were found by reading; this keeps the sixth from being added.
    A task_mark_delivered that follows an await self._say(...) must sit under
    a guard on what that send answered. Tested by removing a guard: with
    `if self._went_ok(_mid_sweep1)` replaced by `if True`, this reds."""
    src = []
    for fn in (Stick._silence_sweep, Stick._say_edit_end, Stick._worker):
        src += inspect.getsource(fn).split("\n")
    bare = []
    for i, line in enumerate(src):
        if "await self._say(" not in line:
            continue
        lhs = line.split("await self._say(")[0].strip().rstrip("=").strip()
        for j in range(i + 1, min(len(src), i + 9)):
            if "task_mark_delivered(" in src[j]:
                if "sent_files" in src[j]:
                    break       # the file path marks the files that went out
                window = src[i + 1:j + 1]
                guarded = any(
                    w.strip().startswith("if self._went_ok(" + lhs)
                    or w.strip().startswith("if " + lhs)
                    or w.strip().startswith("if not " + lhs)
                    for w in window if lhs)
                if not lhs or not guarded:
                    bare.append((i + 1, src[j].strip()))
                break
    assert not bare, f"a task is marked delivered without checking the send: {bare}"
