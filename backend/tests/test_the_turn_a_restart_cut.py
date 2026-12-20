"""What boot says about a turn the last process cut in half.

Three bounds, each of which was missing (12-17):

1. AGE. Nothing stopped boot announcing a turn from four days ago as "I
   restarted while I was working on ...", which is a line about work he has
   forgotten presented as news.
2. ATTEMPTS. A turn that kills the process on every boot was announced at
   every boot, for ever, with no terminal state. Three attempts, then it stops
   being announced and he is told plainly instead.
3. THE SENDING RACE. A turn caught mid-send was closed as "answered" on the
   assumption that the reply arrived. The said ledger answers it: one row per
   line that went to him, carrying the transport's id and the turn it came
   from. Where the ledger has a row the close is evidence; where it has none
   the trace says so rather than a comment asserting it.
"""
import time

from test_core import make_app, run

ASK = "research the best llm apis and compare them"


def _stage(app, tid):
    return app.store.db.execute(
        "SELECT stage FROM turns WHERE id=?", (tid,)).fetchone()["stage"]


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_turn_from_four_days_ago_is_closed_and_not_announced(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.turn_begin("dm", ASK, msg_id=11)
        app.store.db.execute("UPDATE turns SET ts=? WHERE id=?",
                             (time.time() - 4 * 86400, tid))
        app.store.db.commit()
        run(app._boot_recovery())
        assert not [t for t in _texts(app) if "I restarted" in t], _texts(app)
        assert _stage(app, tid) == "interrupted"
    finally:
        srv.stop()


def test_a_turn_that_dies_every_boot_stops_being_announced(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        async def boot_once():
            # the app replays his message on reconnect, so every boot opens a
            # NEW turn row for the same ask - which is why the counter has to
            # be keyed on the ask and not on the row
            app.store.turn_begin("dm", ASK, msg_id=11)
            await app._boot_recovery()

        for _ in range(3):
            run(boot_once())
        announced = [t for t in _texts(app) if "I restarted" in t]
        assert len(announced) == 3, _texts(app)

        run(boot_once())
        texts = _texts(app)
        assert len([t for t in texts if "I restarted" in t]) == 3, texts
        assert "keeps dying with the process" in texts[-1], texts[-1]
        # THE SENTENCE SAYS WHAT HAPPENS NEXT (12-20). It used to promise the
        # trying had stopped for good, and the counter is deleted on the way
        # out, so the next replay of the same ask is tried again - which is
        # what the line says now.
        assert ("stopped bringing it back by myself for now"
                in texts[-1]), texts[-1]
        assert "stopped trying to bring it back" not in texts[-1], texts[-1]
    finally:
        srv.stop()


def test_the_ask_is_tried_again_after_it_gave_up(tmp_path):
    """The giving up is for now, and the code has to agree with the line.

    The attempt counter is deleted when it gives up, so the next boot that
    replays the same ask starts the count again: it is announced as a turn
    the restart cut, not closed as one that has been given up on. That is the
    behaviour the new sentence describes, pinned here so the two cannot drift.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        async def boot_once():
            app.store.turn_begin("dm", ASK, msg_id=11)
            await app._boot_recovery()

        for _ in range(4):
            run(boot_once())
        texts = _texts(app)
        assert ("stopped bringing it back by myself for now"
                in texts[-1]), texts[-1]

        run(boot_once())          # the replay, on the boot after the give-up
        texts = _texts(app)
        assert "I restarted while I was working on" in texts[-1], texts[-1]
        assert "keeps dying with the process" not in texts[-1], texts[-1]
    finally:
        srv.stop()


def test_a_give_up_line_that_cannot_be_written_is_in_the_trace(
        tmp_path, monkeypatch):
    """He hears the line either way, so a receipt that fails is not nothing.

    The write was inside `except Exception: pass`, which left him with a line
    in the chat that the transcript never held and nothing anywhere saying so.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        real = app.store.add_message

        def refuses(chat, role, text, *a, **k):
            if "keeps dying with the process" in str(text):
                raise RuntimeError("disk full")
            return real(chat, role, text, *a, **k)

        monkeypatch.setattr(app.store, "add_message", refuses)

        async def boot_once():
            app.store.turn_begin("dm", ASK, msg_id=11)
            await app._boot_recovery()

        for _ in range(4):
            run(boot_once())
        log = open(app._log_path).read()
        assert "turn_cut_gave_up_unsaid" in log, log[-2000:]
        assert "keeps dying with the process" in _texts(app)[-1], _texts(app)
    finally:
        srv.stop()


def test_a_sending_turn_with_a_said_row_is_closed_on_evidence(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.turn_begin("dm", ASK, msg_id=12)
        app.store.db.execute("UPDATE turns SET stage='sending' WHERE id=?",
                             (tid,))
        app.store.db.commit()
        app.store.said_add("777", None, tid, "the answer that did go out")
        run(app._boot_recovery())
        assert _stage(app, tid) == "answered"
        log = open(app._log_path).read()
        assert '"why": "recorded"' in log, log[-2000:]
        # evidence means no hedge: the line is not said when the ledger knows
        assert not [t for t in _texts(app) if "nothing in the record" in t], \
            _texts(app)
    finally:
        srv.stop()


def test_a_sending_turn_with_no_record_says_the_record_could_not_answer(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.turn_begin("dm", ASK, msg_id=13)
        app.store.db.execute("UPDATE turns SET stage='sending' WHERE id=?",
                             (tid,))
        app.store.db.commit()
        run(app._boot_recovery())
        # the row is closed (a reply that did arrive must never be announced
        # as unfinished) and the log does not pretend it knew - and he is told
        # the one thing that is true either way, because silence about a
        # possibly-lost reply leaves him believing he was answered
        assert _stage(app, tid) == "answered"
        log = open(app._log_path).read()
        assert '"why": "no_record"' in log, log[-2000:]
        said = _texts(app)
        assert said and "nothing in the record says it arrived" in said[-1], said
        assert "If you did not get it, say retry." in said[-1], said[-1]
    finally:
        srv.stop()
