"""Every door into his chat, one at a time.

tests/test_outgoing.py keeps the ledger: it scans every module for a send
that goes round the funnel and fails when the set changes. This file holds
the behaviour behind each entry as it is closed - a site that skipped the
funnel was not caught by a symbol going missing, it was caught by a message
that arrived with no record of it.

One site per section, added as it is fixed, and its line comes out of the
ledger in the same commit.
"""

import asyncio

from stick import tools
from test_core import make_app


def run(c):
    return asyncio.run(c)


def _ctx(store):
    ctx = tools.ToolContext(None, store)
    ctx.is_worker = False
    return ctx


def _said(app):
    return [text for kind, text in app.tg.sent if kind == "text"]


def _rows(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat'"
        " AND role='assistant' ORDER BY id").fetchall()]


# ---- tools.py::_set_reminder, the reminder ack ----

def test_the_reminder_ack_is_recorded_like_every_other_send(tmp_path):
    """A reminder ack that skips the funnel leaves no row, so nothing can
    later answer "was he told?" about a reminder he is waiting for."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app._current_msg_id = 7
        app._reminder_ack_mids = set()
        run(tools._set_reminder({"minutes": 2, "text": "drink water"},
                                _ctx(app.store), app))
        sent = _said(app)
        assert len(sent) == 1, sent
        assert "drink water" in sent[0], sent[0]
        assert _rows(app) == sent, (_rows(app), sent)
        assert app._reminder_ack_mids == {7}
    finally:
        srv.stop()


# ---- goals.py, a goal speaking ----

def test_a_goal_speaking_is_recorded_like_every_other_send(tmp_path):
    """The goals module builds its own send closure, which called the
    transport directly: a goal wrapping up reached him with no row, so
    "did he hear about this goal?" had no answer.

    A HELD LINE IS NOT A SEND (main 12-17). goals.send goes through
    _autonomous_say now, so in his quiet window the line waits for morning -
    and this test used to drive whatever hour the suite happened to run at,
    which made it red before 07:00 and green after. Both halves are pinned
    here instead: inside the window nothing is sent and nothing is recorded,
    outside it the line is sent and recorded like every other send, which is
    the funnel pin this file exists for."""
    from stick import goals as _goals
    from stick import quiet as quiet_mod
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    real = quiet_mod.local_hour
    try:
        _goals.register(app)
        quiet_mod.local_hour = lambda _a: 3          # his night: held
        run(app.goals._finish({"status": "done", "id": 1,
                               "text": "ship the thing",
                               "note": "halfway"}))
        assert _said(app) == [], _said(app)
        assert _rows(app) == [], _rows(app)
        assert app.store.held_all(), "the line was neither sent nor held"
        quiet_mod.local_hour = lambda _a: 8          # his morning: sent
        run(app._flush_held())
        sent = _said(app)
        assert len(sent) == 1, sent
        assert "ship the thing" in sent[0], sent[0]
        assert _rows(app) == sent, (_rows(app), sent)
    finally:
        quiet_mod.local_hour = real
        srv.stop()


# ---- watch.py, a watch firing ----

def test_a_watch_firing_is_recorded_like_every_other_send(tmp_path):
    """The watcher builds the same kind of closure, with the same hole: a
    watch that fired reached him with no row behind it."""
    from stick import watch as _watch
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _watch.register(app)
        run(app.watch._say(["solus: the page changed - look at it."]))
        sent = _said(app)
        assert len(sent) == 1, sent
        assert "the page changed" in sent[0], sent[0]
        assert _rows(app) == sent, (_rows(app), sent)
    finally:
        srv.stop()


# ---- tools.py::_speak, the voice note ----

def test_the_voice_note_goes_through_the_voice_funnel(tmp_path, monkeypatch):
    """The voice note called the transport itself. It carries no caption
    today, so nothing visible changes - what changes is that the only way in
    is the funnel, so a caption added there later is guarded and a second
    door cannot appear unnoticed."""
    from stick import agent as _ag, tts as _tts
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        monkeypatch.setattr(_tts, "engine", lambda cfg: "piper")
        async def _synth(text, cfg, trace=None, **kw):
            return (b"OggS-fake", "ogg")
        monkeypatch.setattr(_tts, "synthesize", _synth)
        _ag._TURN_TEXT.set("say this out loud please")
        seen = []
        real = app._say_voice
        async def spy(audio, ext, caption="", **kw):
            seen.append((audio, ext, caption))
            return await real(audio, ext, caption=caption, **kw)
        app._say_voice = spy
        sent = []

        async def _voice(audio, ext, caption="", **kw):
            sent.append((audio, ext, caption))
            return 42
        app.tg.send_voice = _voice
        run(tools._speak({"text": "hello there"}, _ctx(app.store), app))
        assert sent, "no voice note went out at all"
        assert seen, "the voice note went round the funnel"
    finally:
        _ag._TURN_TEXT.set("")
        srv.stop()


# ---- agent.py::_say_everywhere, the line that has to reach every surface ----

def _everywhere_app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app.tg.known_chats = lambda: [1, 2]

    async def _proactive(text, skip_chat=None, **kw):
        n = 0
        for cid in app.tg.known_chats():
            if skip_chat is not None and int(cid) == int(skip_chat):
                continue
            await app.tg.send(text, chat_id=cid)
            n += 1
        return n
    app.tg.send_proactive = _proactive
    return app, srv


def test_a_line_to_every_surface_is_recorded_once(tmp_path):
    """This is the path a line takes when he is on more than one surface, and
    it called the transport in a loop: both chats got it and nothing held it
    afterwards, which is how a message goes missing quietly."""
    app, srv = _everywhere_app(tmp_path)
    try:
        run(app._say_everywhere("Resumed two jobs after the restart."))
        sent = _said(app)
        assert len(sent) == 2, sent                 # both chats, as before
        assert len(_rows(app)) == 1, _rows(app)     # and one row for the line
        assert _rows(app)[0] == sent[0]
    finally:
        srv.stop()


def test_the_skipped_chat_still_gets_skipped_through_the_funnel(tmp_path):
    app, srv = _everywhere_app(tmp_path)
    try:
        run(app._say_everywhere("Resumed two jobs after the restart.",
                                skip_chat=2))
        assert app.tg.chat_targets == [1], app.tg.chat_targets
        assert len(_rows(app)) == 1, _rows(app)
    finally:
        srv.stop()
