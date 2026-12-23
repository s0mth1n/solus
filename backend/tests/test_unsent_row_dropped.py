"""A line that never went out leaves no row (main 12-17).

Forty call sites write the assistant row themselves and then send through
the funnel. When the transport came back with nothing the row stayed, so the
record held a message he never got. The funnel takes the row back once,
which covers every site, including the ones nobody has read yet.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from stick.agent import CHAT_SESSION  # noqa: E402


def _rows(app, text):
    return app.store.db.execute(
        "SELECT id FROM messages WHERE session=? AND role='assistant'"
        " AND content=?", (CHAT_SESSION, text)).fetchall()


def test_an_offline_answer_that_never_went_out_leaves_no_row(tmp_path):
    """_offline_turn is one of the forty and not one of the guarded five: it
    writes the row, sends, and carries on. On a refused send the row must not
    survive, and the index must not keep it either."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        seen = []
        real = app.trace
        app.trace = lambda e, **f: (seen.append(e), real(e, **f))[1]

        async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
            return None

        app.tg.send = _refuse
        await app._offline_turn("what is on my plate", None)
        new = app.store.db.execute(
            "SELECT content FROM messages WHERE session=? AND"
            " role='assistant'", (CHAT_SESSION,)).fetchall()
        assert not new, f"a row survived a send that never went out: {new}"
        assert "unsent_row_dropped" in seen, seen
        # the index holds no ref to a message that is no longer there: the
        # row and its index entry go together (his own line stays indexed,
        # which is why this asks about orphans rather than about count)
        orphans = app.store.db.execute(
            "SELECT ref FROM vault_fts WHERE source='message' AND ref NOT IN"
            " (SELECT CAST(id AS TEXT) FROM messages)").fetchall()
        assert not orphans, f"the index kept a line he never got: {orphans}"
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()


def test_a_row_a_landed_send_owns_is_never_taken_back(tmp_path):
    """The same words twice in one turn: the first landed and owns its row,
    the second was refused. Removing the owned row would erase something he
    was told, so the drop must leave it alone."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        text = "Done - the file is in your downloads."
        app.store.add_message(CHAT_SESSION, "assistant", text)
        first = await app._say(text)          # the fake transport answers
        assert first
        kept = _rows(app, text)
        assert len(kept) == 1, kept

        async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
            return None

        app.tg.send = _refuse
        assert not await app._say(text)
        assert _rows(app, text) == kept, (
            "the row a landed send owns was taken back")
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()


def test_only_the_newest_of_two_identical_rows_is_dropped(tmp_path):
    """Two rows with the same words, neither owned by a send: the drop takes
    the newest, which is the one this send wrote. The older one is something
    he was told in an earlier turn and is not this turn's to remove."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        text = "Same words twice."
        older = app.store.add_message(CHAT_SESSION, "assistant", text)
        # THE WINDOW IS TWO WINDOWS NOW, AND ONLY ONE OF THEM IS IN THE ROW
        # (12-18). add_message keeps a floor in memory - the last assistant
        # line this process wrote or tried to write, per session, on the same
        # five-second window - so a lost row cannot turn one line into two.
        # That floor is keyed on (session, words) with a wall-clock stamp, and
        # aging the row's ts does not reach it: the second call below was
        # refused, and this test failed on `newer is None` from 4eb2567b until
        # these lines were added. Both marks are aged here, which is what sixty
        # seconds passing would actually do to each of them.
        app.store.db.execute("UPDATE messages SET ts=ts-60 WHERE id=?",
                             (older,))
        app.store.db.commit()
        # THE FLOOR IS (words, stamp, row id) SINCE 12-18: the third field is
        # what says whether the line is still on top, so aging the stamp has
        # to carry it. Unpacking two values here was the test reading a shape
        # the store no longer has.
        for _k, _v in list(getattr(app.store, "_said_mem", {}).items()):
            app.store._said_mem[_k] = (_v[0], _v[1] - 60, _v[2])
        newer = app.store.add_message(CHAT_SESSION, "assistant", text)
        assert newer and newer != older, (older, newer)

        async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
            return None

        app.tg.send = _refuse
        await app._say(text)
        left = [r[0] for r in _rows(app, text)]
        assert left == [older], f"the wrong row was dropped: {left}"
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()


def test_a_group_ack_that_never_went_out_leaves_no_sibling_marked(tmp_path):
    """One line covers every sibling. When that line is refused, the siblings
    used to be marked told anyway, so a refused group ack left every sibling
    silent for good. _ack_task is stubbed to report the refusal here, which
    is what the guarded version reports; the group path is what is tested."""
    import json
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        started = []
        app._start_worker = lambda *a, **k: started.append(a[0])
        app._react_pick = lambda *a, **k: None
        app._current_msg_id = 4242

        async def _refused_ack(task_id, origin, ask=""):
            return False

        app._ack_task = _refused_ack
        out = await app._delegate_group({
            "goal": "compare three vendors",
            "tasks": [{"title": "one", "brief": "part one"},
                      {"title": "two", "brief": "part two"},
                      {"title": "three", "brief": "part three"}]})
        gid = json.loads(out)["group"]
        ids = json.loads(app.store.kv_get(f"group:{gid}"))
        acked = [t for t in ids if app.store.task_acked(t)]
        assert not acked, (
            "siblings were marked told although the one line covering them "
            f"never went out: {acked}")

        # the control: when the line went out, the siblings are marked. A
        # second group in the same turn is refused by design, so this one
        # arrives as a new message.
        app._current_msg_id = 4343

        async def _told_ack(task_id, origin, ask=""):
            return True

        app._ack_task = _told_ack
        out3 = await app._delegate_group({
            "goal": "compare three last vendors",
            "tasks": [{"title": "six", "brief": "part six"},
                      {"title": "seven", "brief": "part seven"}]})
        gid3 = json.loads(out3)["group"]
        ids3 = json.loads(app.store.kv_get(f"group:{gid3}"))
        # ids3[0] is the task _ack_task itself marks, and that is stubbed
        # here: what this checks is the siblings the group loop marks
        assert all(app.store.task_acked(t) for t in ids3[1:]), (
            "siblings were not marked told although the line went out")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()


def test_an_ack_that_never_went_out_marks_nothing_and_writes_no_row(tmp_path):
    """The ack is the one line that says the work started, and it is never
    retried once the task is marked. A refused send must leave the task
    unacked, write no row, and report the refusal - which is also what the
    group path asks before it marks every sibling told."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        tid = app.store.task_create("read the statement", "summarise it")

        async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
            return None

        app.tg.send = _refuse
        told = await app._ack_task(tid, 99, "read the statement")
        assert told is False, "a refused ack reported that he was told"
        assert not app.store.task_acked(tid), (
            "the task was marked acked on a line that never went out")
        rows = app.store.db.execute(
            "SELECT content FROM messages WHERE session=? AND"
            " role='assistant'", (CHAT_SESSION,)).fetchall()
        assert not rows, f"a row was written for an ack he never got: {rows}"

        # the control: a transport that answers marks it, and the task
        # cannot be acked twice
        app.tg.send = type(app.tg).send.__get__(app.tg, type(app.tg))
        assert await app._ack_task(tid, 99, "read the statement") is True
        assert app.store.task_acked(tid)
        assert await app._ack_task(tid, 99, "read the statement") is False
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()
