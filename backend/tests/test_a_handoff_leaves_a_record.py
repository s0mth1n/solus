"""VISION rule 85: a job that needs a power its role does not have does its
part and hands off; the step happens only through the role that holds it, and
the record shows who did what.

Before, a handed-back piece left only trace lines, the answer did not say
which part the front did, and a scheduled job on the reduced tool set that
needed the browser just said it could not. Now each piece is a note on the
task, the answer names what the front did itself, and the reduced job's
browser step becomes a card that runs it only on his tap."""
import asyncio
import json
import time

from stick import tools
from test_core import make_app

ARGS = {"name": "Priya", "words": "I will be late"}


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.HANDBACK_WAIT_S = 0.2
    cur = app.store.db.execute(
        "INSERT INTO tasks (title, brief, status, created) "
        "VALUES ('Morning news', 'read the news', 'running', ?)",
        (time.time(),))
    app.store.db.commit()
    return app, srv, cur.lastrowid


def _with_send(result):
    def fake(args, ctx, ap):
        return result
    tools._IMPLS["send_person"] = fake


def test_a_handed_back_piece_leaves_a_note_saying_who_did_it(tmp_path):
    app, srv, tid = _app(tmp_path)
    _with_send("Sent to Priya: I will be late.")
    try:
        app.handback(tid, "send_person", ARGS)
        asyncio.run(app._run_handbacks(tid, {"text": "Drafted the note."}))
        notes = app.store.notes_of(tid, "handback")
        assert len(notes) == 1, notes
        assert "the send" in notes[0] and "I did it" in notes[0], notes
        assert "Sent to Priya" in notes[0], notes
    finally:
        tools._IMPLS.pop("send_person", None)
        srv.stop()


def test_the_answer_says_which_part_the_front_did(tmp_path):
    app, srv, tid = _app(tmp_path)
    _with_send("Sent to Priya: I will be late.")
    try:
        app.handback(tid, "send_person", ARGS)
        out = asyncio.run(app._run_handbacks(tid, {"text": "Drafted it."}))
        text = out["text"]
        assert text.startswith("Drafted it."), text
        assert "I took care of the send myself" in text, text
    finally:
        tools._IMPLS.pop("send_person", None)
        srv.stop()


def test_a_failed_piece_is_recorded_as_failed(tmp_path):
    app, srv, tid = _app(tmp_path)
    _with_send("error: Priya has no chat linked")
    try:
        app.handback(tid, "send_person", ARGS)
        out = asyncio.run(app._run_handbacks(tid, {"text": "Drafted it."}))
        notes = app.store.notes_of(tid, "handback")
        assert len(notes) == 1, notes
        assert "it failed: Priya has no chat linked" in notes[0], notes
        assert "took care of" not in out["text"], out["text"]
    finally:
        tools._IMPLS.pop("send_person", None)
        srv.stop()


def test_a_reduced_scheduled_job_hands_off_instead_of_refusing(tmp_path):
    app, srv, tid = _app(tmp_path)
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.task_id = tid
        ctx.scheduled_reduced = True
        call = {"function": {"name": "browser_open", "arguments":
                             json.dumps({"url": "https://example.org/news"})}}
        told = asyncio.run(app._worker_tool_inner(call, ctx, tid))
        assert "handed to the owner" in told, told
        assert "mark the job or goal for full tools" not in told, told
        held = app.__dict__["_handbacks"][str(tid)]
        assert held[0]["needs_owner"] is True, held

        ran = []
        real = app._worker_tool_inner

        async def spy(call, ctx, task_id):
            if call["function"]["name"] == "browser_open":
                ran.append(bool(getattr(ctx, "scheduled_reduced", False)))
                return "Opened https://example.org/news: 12 headlines."
            return await real(call, ctx, task_id)
        app._worker_tool_inner = spy

        async def go():
            out = await app._run_handbacks(tid, {"text": "Here is the news."})
            assert ran == [], "the step ran before he tapped"
            cards = " ".join(str(b) for _k, b in app.tg.sent)
            pend = next(iter(app.pending_approvals.values()))
            pend["granted"] = True
            pend["event"].set()
            for _ in range(50):
                await asyncio.sleep(0.02)
                if ran:
                    break
            await asyncio.sleep(0.2)
            return out, cards
        out, cards = asyncio.run(go())
        assert "needs the browser for one step" in cards, cards[-400:]
        assert "Morning news" in cards, cards[-400:]
        assert "waiting on your tap" in out["text"], out["text"]
        assert ran == [False], ran          # ran once, with the full set
        notes = app.store.notes_of(tid, "handback")
        assert "the browser step; it is waiting on your tap" in notes[0], notes
        assert "the browser step; I did it: Opened" in notes[-1], notes
    finally:
        srv.stop()
