"""Row 89: the credential pool, end to end.

Two claims, each pinned through the real call path rather than by writing the
pool's dicts by hand:

1. A 429 on one of several interchangeable keys (same model, same endpoint -
   the NIM shape) moves the turn to the next key, and the 429'd key stays out
   of the rotation while it cools. The keys are told apart by the key they
   send, because their host is the same.

2. That cooldown survives a restart. The process after a restart is a new LLM
   (and, in the third test, a new Stick) on the same data dir: it must not
   hand the cooled key back to the provider on its first turn, and the
   deadline it holds is the old one, not a fresh clock.

tests/test_pool_state_survives_restart.py pins the record's rules (expired
deadlines dropped, names filtered to config, the streak's rung, _parked not
persisted) by poking the dicts directly; this file is the path a 429 really
takes into the record and back out.
"""
import asyncio
import time

import httpx

from stick.config import Config, Provider
from stick.llm import LLM
from stick.store import Store

KEY1 = "Bearer key-1"


def _cfg(tmp_path, monkeypatch):
    provs = [Provider(name=f"k{i}", base_url="http://nim.local/v1",
                      api_key_env=f"K_{i}", model="m1", rpm=35)
             for i in range(1, 4)]
    for i in range(1, 4):
        monkeypatch.setenv(f"K_{i}", f"key-{i}")
    return Config(telegram_token_env="T", allowed_users=[1],
                  providers=provs, data_dir=str(tmp_path))


def _ok():
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 3}})


def _wire(llm, seen):
    """Key 1 is rate limited for longer than the all-cooling wait; the other
    two answer. Every request's key is recorded."""
    async def handler(request):
        auth = request.headers.get("authorization")
        seen.append(auth)
        if auth == KEY1:
            return httpx.Response(429, headers={"Retry-After": "120"},
                                  json={"error": "rate"})
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _turn(llm):
    return asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                                light=True))


def _hit_key1(llm, seen):
    """Run turns until the rotation reaches key 1 (at most one lap of three).
    Every turn must still be answered: the 429 moves it, it does not fail it."""
    for _ in range(3):
        before = len(seen)
        out = _turn(llm)
        assert out.get("content") == "ok", out
        mine = seen[before:]
        if KEY1 in mine:
            after = mine[mine.index(KEY1) + 1:]
            assert after and all(a != KEY1 for a in after), (
                f"the 429 on key 1 did not move the turn to another key: {mine}")
            return
    raise AssertionError(f"the rotation never reached key 1: {seen}")


def test_a_429_on_one_interchangeable_key_moves_the_turn_to_the_next(
        tmp_path, monkeypatch):
    llm = LLM(_cfg(tmp_path, monkeypatch))
    seen = []
    _wire(llm, seen)
    _hit_key1(llm, seen)
    assert llm._down_until.get("k1", 0) > time.time() + 60, (
        "key 1 was not put on cooldown for the window the server named",
        llm._down_until)

    seen.clear()
    for _ in range(6):
        assert _turn(llm).get("content") == "ok"
    assert KEY1 not in seen, (
        f"the cooling key was handed back to the provider: {seen}")
    assert {"Bearer key-2", "Bearer key-3"} <= set(seen), (
        f"the two healthy keys did not share the turns: {seen}")


def test_a_429_cooldown_survives_a_restart_and_the_key_stays_quiet(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    llm = LLM(cfg)
    llm.usage_store = Store(cfg.data_dir)
    seen = []
    _wire(llm, seen)
    _hit_key1(llm, seen)
    deadline = llm._down_until["k1"]

    # the restart: a new process, a new store handle on the same data dir,
    # the same config
    fresh = LLM(_cfg(tmp_path, monkeypatch))
    fresh.usage_store = Store(cfg.data_dir)
    fresh.load_pool_state()
    assert abs(fresh._down_until.get("k1", 0) - deadline) < 2, (
        "the restart lost key 1's cooldown or restarted its clock",
        deadline, fresh._down_until)

    after = []
    _wire(fresh, after)
    for _ in range(6):
        assert _turn(fresh).get("content") == "ok"
    assert KEY1 not in after, (
        f"after the restart the 429'd key was handed straight back: {after}")


def test_a_restarted_app_reads_the_pool_back_at_boot(tmp_path, monkeypatch):
    """The read happens where the store is attached, in Stick.__init__, not
    only when a test calls load_pool_state itself."""
    from test_core import APPS, FakeTG, make_cfg
    from stick.agent import Stick
    provs = _cfg(tmp_path, monkeypatch).providers
    cfg = make_cfg(tmp_path, provs)
    first = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    APPS.append(first)
    seen = []
    _wire(first.llm, seen)
    _hit_key1(first.llm, seen)
    deadline = first.llm._down_until["k1"]

    cfg2 = make_cfg(tmp_path, _cfg(tmp_path, monkeypatch).providers)
    second = Stick(cfg2, Store(cfg2.data_dir), LLM(cfg2), FakeTG())
    APPS.append(second)
    assert abs(second.llm._down_until.get("k1", 0) - deadline) < 2, (
        "a restarted app forgot which key was cooling", second.llm._down_until)


def test_a_key_that_recovered_does_not_come_back_with_its_old_streak(
        tmp_path, monkeypatch):
    """A success resets the ladder, and the record has to hear about it.

    The streak was written on every failure and never on the success that
    cleared it, so a key that 429'd once, cooled, and then served for hours
    came back from a restart still carrying the old streak: its next 429 got
    the second rung's five minutes instead of the first rung's one, and a key
    that had recovered three times was parked on its first failure after the
    restart."""
    cfg = _cfg(tmp_path, monkeypatch)
    llm = LLM(cfg)
    llm.usage_store = Store(cfg.data_dir)
    limited = {"left": 1}
    seen = []

    async def handler(request):
        auth = request.headers.get("authorization")
        seen.append(auth)
        if auth == KEY1 and limited["left"]:
            limited["left"] -= 1
            return httpx.Response(429, headers={"Retry-After": "1"},
                                  json={"error": "rate"})
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    _hit_key1(llm, seen)
    assert llm._fails.get("k1", (0, 0))[0] == 1, llm._fails

    time.sleep(1.2)                     # the server's window runs out
    seen.clear()
    for _ in range(3):                  # one lap: key 1 serves again
        assert _turn(llm).get("content") == "ok"
    assert KEY1 in seen, f"key 1 never served after its window: {seen}"
    assert "k1" not in llm._fails, llm._fails

    fresh = LLM(_cfg(tmp_path, monkeypatch))
    fresh.usage_store = Store(cfg.data_dir)
    fresh.load_pool_state()
    assert "k1" not in fresh._fails, (
        "the restart restored a streak the key had already cleared",
        fresh._fails)
