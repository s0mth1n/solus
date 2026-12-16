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


def _live(app, turn, stale_by=0.0):
    """Make the ledger row the turn this process is running, in the reaper's
    own fields: _turn_started and _turn_progress. stale_by pushes the
    watchdog into the past, which is the reaper's definition of a corpse."""
    async def go():
        loop = asyncio.get_running_loop()
        app._turn_row = turn
        app._turn_started = loop.time()
        app._turn_progress = loop.time() - stale_by
    run = __import__("tests.test_core", fromlist=["run"]).run
    run(go())


def _open_turn(app, live=True):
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
    if live:
        _live(app, turn)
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


def test_a_turn_that_is_no_longer_alive_does_not_hold_the_fold(tmp_path):
    """A row left 'running' by a turn that died is reported by the boot
    sweep on the next restart - main's own test pins that - so it must not
    also hold compression back for ever or keep claiming to be in flight
    while the process is up."""
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, ask_id = _open_turn(app, live=False)
        # the watchdog went stale: the reaper's own corpse test, aged past
        # the cap it derives from plus the grace plus a minute
        _live(app, turn, stale_by=app.cfg.front_timeout + 45 + 60)
        assert run(app._roll_summary()) is True
        assert "OPEN TURN" not in app.store.chat_summary()["text"], \
            "a dead turn still claims to be running"
        assert app.store.chat_summary()["upto"] >= ask_id, \
            "a dead turn still held the fold back"
        row = app.store.db.execute("SELECT stage FROM turns WHERE id=?",
                                   (turn,)).fetchone()
        assert row["stage"] == "running", \
            "closing the row is the boot sweep's job, not compression's"
    finally:
        srv.stop()


def test_a_turn_parked_on_a_second_card_keeps_its_protection(tmp_path):
    """A parked turn refreshes its watchdog every iteration of the turn's
    wait loop, so however long it has been parked - two approval cards, an
    hour - it is still work, and its ask is still held and still named."""
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, ask_id = _open_turn(app)
        # hours into the turn, watchdog fresh: parked on a card, not dead
        app.store.db.execute("UPDATE turns SET ts=ts-7200 WHERE id=?",
                             (turn,))
        app.store.db.commit()
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        # fixed expectation, not a constant read back: the row is two hours
        # old and the turn is still work, so the ask is still held
        assert ASK in text, "a parked turn lost its ask in the summary"
        assert app.store.chat_summary()["upto"] < ask_id, \
            "a parked turn's ask was folded away"
    finally:
        srv.stop()


def test_a_failed_turn_does_not_keep_claiming_to_be_running(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, _ask_id = _open_turn(app)
        assert run(app._roll_summary()) is True
        app.store.turn_close(turn, "failed")
        _fill(app, 40, start=300)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert "OPEN TURN" not in text, text
    finally:
        srv.stop()


def test_repeated_rolls_while_held_do_not_spin(tmp_path):
    """A long turn with nothing foldable before the ask: each roll returns
    False after the two reads and touches neither the summary nor the
    model, so a caller that rolls on every message cannot spin."""
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, ask_id = _open_turn(app)
        assert run(app._roll_summary()) is True
        before = app.store.chat_summary()
        calls = len(srv.requests)
        _fill(app, 30, start=400)
        for _ in range(3):
            assert run(app._roll_summary()) is False
        after = app.store.chat_summary()
        assert after["upto"] == before["upto"] and after["text"] == before["text"]
        assert len(srv.requests) == calls, "a held roll called the model"
    finally:
        srv.stop()


def test_the_reaper_and_the_fold_share_one_grace(tmp_path):
    """They agree by construction, not because two literals happen to be 45:
    both ask _turn_alive. Change the grace and both move together."""
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        turn, ask_id = _open_turn(app)
        cap = app.cfg.front_timeout
        # a watchdog 100 seconds past the cap: alive with a 300s grace,
        # dead with the default 45
        _live(app, turn, stale_by=cap + 100)

        app.REAPER_GRACE_S = 300.0
        async def alive():
            import asyncio
            return app._turn_alive(asyncio.get_running_loop().time())
        assert run(alive()) is True, \
            "the grace the fold reads is not the grace it compares"
        assert run(app._roll_summary()) is True
        assert app.store.chat_summary()["upto"] < ask_id

        app.REAPER_GRACE_S = 45.0
        assert run(alive()) is False, \
            "the corpse test does not follow REAPER_GRACE_S"
    finally:
        srv.stop()
