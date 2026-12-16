"""Compression over a conversation with an open turn.

The durable turn writes his ask down before any work starts, so a restart
can finish it or say it did not. Compression folds old messages into the
rolling summary, and the fold does not know a turn is open: measured on
solus/durable-turn, a chat with an open turn rolled past the ask, the
summary did not mention it, and the history the model reads afterwards no
longer contained it - durable in the store, gone from what he sees.
"""
import asyncio


ASK = "book the 6pm slot for mom's flight to delhi"
SUMMARY = ("He chatted about codes and the weather. Nothing else was "
           "decided here. This summary is long enough to pass the length "
           "check on its own.")


def _app(tmp_path, replies=None):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, replies if replies is not None
                        else [{"content": SUMMARY}])
    app.cfg.history_messages = 4
    return app, srv


def _fill(app, n, start=0):
    for i in range(start, start + n):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"message {i} code Q{i:04d}x")


def _open_turn(app):
    """A conversation with an open turn on the ask, past the roll trigger.

    The order is the production one: his message is the newest row when the
    turn opens (the channel writes it, then _handle_inner opens the ledger
    row), and the chat carries on while the turn runs."""
    _fill(app, 60)
    app.store.add_message("chat", "user", ASK)
    ask_id = app.store.db.execute(
        "SELECT MAX(id) m FROM messages").fetchone()["m"]
    turn = app.store.turn_begin("chat", ASK, msg_id=777)
    _fill(app, 6, start=60)
    return turn, ask_id


def test_compression_does_not_fold_the_ask_of_an_open_turn(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, ask_id = _open_turn(app)
        assert run(app._roll_summary()) is True
        sm = app.store.chat_summary()
        history = app.store.chat_rows_after(sm["upto"], "chat")
        assert any(ASK in (r["content"] or "") for r in history), \
            "the fold swallowed the ask the open turn is running on"
        row = app.store.db.execute("SELECT stage FROM turns WHERE id=?",
                                   (turn,)).fetchone()
        assert row["stage"] == "running"
    finally:
        srv.stop()


def test_the_summary_names_the_ask_a_turn_is_running_on(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        _open_turn(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert ASK in text, "the summary does not carry the ask verbatim"
        assert "still running" in text.lower(), \
            "the summary does not say the ask is one a turn is running on"
    finally:
        srv.stop()


def test_a_closed_turn_does_not_hold_the_fold_back(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, ask_id = _open_turn(app)
        app.store.turn_close(turn, "answered")
        assert run(app._roll_summary()) is True
        assert app.store.chat_summary()["upto"] >= ask_id, \
            "a closed turn still held the fold back"
    finally:
        srv.stop()


def test_the_line_goes_when_the_turn_closes(tmp_path):
    """A summary that still says "still running" after the turn answered is
    the same lie the other way round, so the line is replaced on every roll
    rather than stacked."""
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, _ask_id = _open_turn(app)
        assert run(app._roll_summary()) is True
        assert "OPEN TURN" in app.store.chat_summary()["text"]
        app.store.turn_close(turn, "answered")
        _fill(app, 40, start=100)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert "OPEN TURN" not in text, text
        assert text.count("OPEN TURN") == 0
    finally:
        srv.stop()
