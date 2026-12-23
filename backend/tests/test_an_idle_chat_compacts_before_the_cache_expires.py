"""Board row 142: a quiet chat on a cached route is folded at the prompt-cache
edge, so his next message does not resend up to 30 extra raw rows.

The fold already happened by size alone (history + ROLL_EVERY rows past the
summary). On a route whose cache expires (Anthropic, five minutes), the next
turn pays a fresh cache write anyway, so folding just before the edge costs no
extra miss and runs while he is away."""
import asyncio
import time

from stick import compact
from test_core import make_app, run


def _cached_app(tmp_path, host="https://api.anthropic.com/v1"):
    app, srv = make_app(tmp_path, [])
    p = app.cfg.providers[0]
    p.base_url = host
    app.cfg.prompt_cache = True
    app._last_front_served = p.name
    calls = []

    async def light(messages, **kw):
        calls.append(messages)
        return {"content": "He talked about the garden, the trip to Pune "
                           "and the boiler service at length."}
    app.llm.chat = light
    return app, srv, calls


def _fill(app, n, age_s):
    for i in range(n):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"line {i} about the garden")
    app.store.db.execute("UPDATE messages SET ts=?", (time.time() - age_s,))
    app.store.db.commit()


def _after_summary(app):
    upto = int(app.store.chat_summary("chat").get("upto") or 0)
    return app.store.chat_rows_after(upto, "chat")


def test_an_idle_chat_on_a_cached_route_folds_at_the_cache_edge(tmp_path):
    app, srv, calls = _cached_app(tmp_path)
    try:
        keep = app.cfg.history_messages
        _fill(app, keep + 10, 260)
        assert run(app._idle_fold_once(time.time()))
        assert len(calls) == 1
        assert app.store.chat_summary("chat").get("upto")
        assert len(_after_summary(app)) == keep
    finally:
        srv.stop()


def test_nothing_folds_before_the_edge(tmp_path):
    app, srv, calls = _cached_app(tmp_path)
    try:
        _fill(app, app.cfg.history_messages + 10, 200)
        assert not run(app._idle_fold_once(time.time()))
        assert not calls
        assert not app.store.chat_summary("chat").get("upto")
    finally:
        srv.stop()


def test_a_route_with_no_priced_cache_never_folds_idle(tmp_path):
    app, srv, calls = _cached_app(tmp_path, host="https://openrouter.ai/api/v1")
    try:
        _fill(app, app.cfg.history_messages + 10, 260)
        assert not run(app._idle_fold_once(time.time()))
        assert not calls
    finally:
        srv.stop()


def test_the_prompt_cache_switch_off_turns_it_off(tmp_path):
    app, srv, calls = _cached_app(tmp_path)
    try:
        app.cfg.prompt_cache = False
        _fill(app, app.cfg.history_messages + 10, 260)
        assert not run(app._idle_fold_once(time.time()))
        assert not calls
    finally:
        srv.stop()


def test_one_fold_per_idle_stretch(tmp_path):
    app, srv, calls = _cached_app(tmp_path)
    try:
        keep = app.cfg.history_messages
        _fill(app, keep + 10, 260)
        run(app._idle_fold_once(time.time()))
        run(app._idle_fold_once(time.time() + 30))
        assert len(calls) == 1
        # he writes again and goes quiet again: a new stretch folds again
        for i in range(4):
            app.store.add_message("chat", "user", f"new line {i}")
        app.store.db.execute("UPDATE messages SET ts=?",
                             (time.time() - 260,))
        app.store.db.commit()
        assert run(app._idle_fold_once(time.time()))
        assert len(calls) == 2
    finally:
        srv.stop()


def test_an_open_turn_is_not_folded_while_idle(tmp_path):
    app, srv, calls = _cached_app(tmp_path)
    try:
        _fill(app, app.cfg.history_messages + 10, 260)
        app._live_open_turns = lambda session="chat": [{"since_msg": 1}]
        assert not run(app._idle_fold_once(time.time()))
        assert not calls
    finally:
        srv.stop()


def test_the_size_rule_is_unchanged(tmp_path):
    app, srv, calls = _cached_app(tmp_path)
    try:
        _fill(app, app.cfg.history_messages + 10, 260)
        assert not run(app._roll_summary())
        assert not calls
    finally:
        srv.stop()


def test_edge_delay_matches_the_source():
    assert compact.edge_delay_s(300) == 250
    assert compact.edge_delay_s(3600) == 3000
    assert compact.edge_delay_s(10) is None
    assert compact.edge_delay_s(12) == 2


def test_the_loop_is_registered_and_wired(tmp_path):
    from stick import loops
    app, srv = make_app(tmp_path, [])
    try:
        assert loops.LOOPS["idle_fold"]["wrapped"]
        assert app._loop_functions()["idle_fold"] == app._idle_fold_loop
    finally:
        srv.stop()
