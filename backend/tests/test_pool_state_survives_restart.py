"""What the key pool knows survives a restart - and what must not.

LLM._down_until, _setaside and _fails were created empty at construction, so a
restart forgot every cooldown: the next turn handed a 429'd key straight back to
the provider and re-climbed the ladder from its first rung, which is the thing
a key pool exists to prevent.

Two things must NOT come back: a key that was parked (the restart is the retry
path for a key he has just fixed), and a deadline that has already passed (a
cooldown that restarts its clock on every boot can extend for ever).
"""
import time

from test_core import make_app
from solus.llm import LLM


def _reloaded(app):
    """A second LLM on the same store and config: the process after a restart."""
    fresh = LLM(app.cfg)
    fresh.usage_store = app.store
    fresh.load_pool_state()
    return fresh


def _key(app):
    return app.cfg.providers[0].name


def test_a_cooldown_keeps_its_deadline_across_a_restart(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        key = _key(app)
        deadline = time.time() + 900
        app.llm._down_until[key] = deadline
        app.llm.save_pool_state()
        fresh = _reloaded(app)
        assert key in fresh._down_until, "the cooldown was forgotten"
        assert abs(fresh._down_until[key] - deadline) < 2, (
            "the deadline moved: it was read as a duration and restarted its "
            f"clock ({fresh._down_until[key]} vs {deadline})")
    finally:
        srv.stop()


def test_an_expired_cooldown_is_not_honoured_after_a_restart(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        key = _key(app)
        app.llm._down_until[key] = time.time() - 5
        app.llm.save_pool_state()
        fresh = _reloaded(app)
        assert key not in fresh._down_until, (
            "a deadline that had already passed came back and would bench the "
            "key again")
    finally:
        srv.stop()


def test_a_key_removed_from_config_is_not_resurrected(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.llm._down_until["a-key-that-is-gone"] = time.time() + 900
        app.llm._fails["a-key-that-is-gone"] = (3, time.time())
        app.llm._setaside["a-key-that-is-gone"] = time.time() + 900
        app.llm._setaside_reason["a-key-that-is-gone"] = "rate limited"
        app.llm.save_pool_state()
        fresh = _reloaded(app)
        assert "a-key-that-is-gone" not in fresh._down_until
        assert "a-key-that-is-gone" not in fresh._fails
        assert "a-key-that-is-gone" not in fresh._setaside
    finally:
        srv.stop()


def test_a_key_in_config_is_unaffected_by_a_deadline_for_another_name(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        key = _key(app)
        app.llm._down_until["someone-else"] = time.time() + 900
        app.llm.save_pool_state()
        fresh = _reloaded(app)
        assert key not in fresh._down_until, (
            "a deadline for one key was applied to another")
    finally:
        srv.stop()


def test_the_failure_streak_comes_back_at_its_rung(tmp_path):
    """A key that had climbed to the 900-second rung must come back at 900, not
    at 60: the ladder is indexed by the streak, so losing the streak resets the
    clock as surely as losing the deadline."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        key = _key(app)
        ts = time.time() - 60
        app.llm._fails[key] = (3, ts)
        app.llm.save_pool_state()
        fresh = _reloaded(app)
        assert key in fresh._fails, "the streak was forgotten"
        assert fresh._fails[key][0] == 3, (
            f"the streak came back as {fresh._fails[key][0]}: the next failure "
            "would get the first rung's cooldown again")
        assert abs(fresh._fails[key][1] - ts) < 2
    finally:
        srv.stop()


def test_a_parked_key_is_not_persisted(tmp_path):
    """The restart is how he retries a key he has just fixed. A record that
    carried parked keys would keep a fixed key parked until someone edited a
    file."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        key = _key(app)
        app.llm.__dict__.setdefault("_parked", {})[key] = "bad API key"
        app.llm.save_pool_state()
        raw = app.store.kv_get(LLM.POOL_STATE_KEY, "")
        assert "parked" not in raw, raw
        fresh = _reloaded(app)
        assert not fresh.__dict__.get("_parked"), (
            "a parked key came back parked after a restart")
    finally:
        srv.stop()
