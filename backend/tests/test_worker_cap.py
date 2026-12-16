"""Worker pool: default cap of 4, explicit cap honoured, 0 = uncapped."""
import asyncio

import pytest

from solus import agent as A
from solus.config import Config, load


def cfg(n=None, tmp="/tmp"):
    from solus.config import Provider
    c = Config(telegram_token_env="T", allowed_users=[1], data_dir=tmp,
               providers=[Provider(name="p", base_url="https://x",
                                   api_key_env="K", model="m")])
    if n is not None:
        c.max_workers = n
    return c


def test_default_cap_is_four_and_validates():
    # subagent-pool survey: the shipped default is a cap of 4; an
    # explicit 0 still means no fixed cap
    c = cfg()
    assert c.max_workers == 4 and A.effective_workers(c) == 4
    c.validate()                                   # no complaint
    c.max_workers = 0
    assert A.effective_workers(c) == 0


def test_explicit_caps_pass_through_and_bad_values_flagged():
    for n in (1, 2, 5):
        assert A.effective_workers(cfg(n)) == n
    with pytest.raises(ValueError, match="max_workers"):
        cfg(-1).validate()
    c = cfg(64)
    c.workers_max = 8                               # explicit cap wins over the
    c.validate()                                    # auto-scale ceiling
    assert A.effective_workers(c) == 64
    c = cfg(0)
    c.workers_max = 1                               # irrelevant when uncapped
    c.validate()
    c.max_workers = -3
    assert A.effective_workers(c) == 0              # never a negative semaphore


def test_semaphore_sizes():
    assert A._sem(0)._value == A.UNCAPPED
    assert A._sem(1)._value == 1
    assert A._sem(500)._value == 500
    assert A._sem(-4)._value == A.UNCAPPED


async def _run(sem, n, hold=0.02):
    cur = peak = 0

    async def job():
        nonlocal cur, peak
        async with sem:
            cur += 1
            peak = max(peak, cur)
            await asyncio.sleep(hold)
            cur -= 1
    await asyncio.gather(*[job() for _ in range(n)])
    return peak


def test_uncapped_runs_all_at_once_one_serialises_high_number_fits():
    assert asyncio.run(_run(A._sem(0), 60)) == 60
    assert asyncio.run(_run(A._sem(1), 6, 0.005)) == 1
    assert asyncio.run(_run(A._sem(500), 60)) == 60
    assert asyncio.run(_run(A._sem(3), 9, 0.005)) == 3


def test_yaml_default_and_override(tmp_path):
    base = tmp_path / "c.yaml"
    import os
    src = open(os.path.join(os.path.dirname(__file__), "..", "config.example.yaml")).read()
    base.write_text(src)
    os.environ.setdefault("TELEGRAM_BOT_TOKEN", "x")
    # NOT A SKIP (12-16): this used to be `except Exception: pytest.skip(...)`,
    # so the day the example config stopped loading - the one regression this
    # test exists to catch - it reported nothing at all. An example that does
    # not load is a defect, not an environment fact: the loader treats a
    # missing provider key as "that entry is skipped", so a load failure here
    # is the file, not the box.
    c = load(str(base))
    assert c.max_workers == 4
    base.write_text(src.replace("workers: 4 ", "workers: 1 ", 1))
    assert load(str(base)).max_workers == 1
    base.write_text(src.replace("workers: 4 ", "workers: 64 ", 1))
    assert load(str(base)).max_workers == 64


def test_llm_concurrency_default_uncapped_and_explicit(tmp_path):
    from solus.llm import LLM
    c = cfg(None, str(tmp_path))
    assert c.llm_max_concurrent == 0
    assert LLM(c)._sem._value == 1_000_000
    for n, want in ((1, 1), (3, 3), (200, 200)):
        c.llm_max_concurrent = n
        assert LLM(c)._sem._value == want
    c.llm_max_concurrent = -1
    with pytest.raises(ValueError, match="llm_max_concurrent"):
        c.validate()
    c.llm_max_concurrent = -1
    assert LLM(c)._sem._value == 1_000_000        # never a negative semaphore


def test_delegate_task_model_pin_reaches_the_worker(tmp_path):
    """subagent-pool survey 3: delegate_task(model=...) pins the task to
    that provider entry; the chain stays the fallback (WORKER_PREF)."""
    import sys, os
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run
    from solus.llm import WORKER_PREF

    script = [
        {"tool_calls": [("delegate_task", {
            "title": "t", "brief": "b", "model": "p2"})]},
        {"content": ""},
        {"content": "STATUS: DONE\nreport"},
    ]
    app, srv = make_app(tmp_path, script, two_providers=True)
    seen = []
    orig_chat = app._chat

    async def spy(*a, **k):
        seen.append(WORKER_PREF.get())
        return await orig_chat(*a, **k)
    app._chat = spy

    async def go():
        await app.handle({"text": "do it", "message_id": 1})
        for _ in range(400):
            row = app.store.tasks()[0]
            if row["status"] in ("done", "failed"):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("worker never finished")
    import asyncio
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    assert app.store.tasks()[0]["status"] == "done"
    assert "p2" in seen            # the worker ran under the pin


def test_delegate_task_unknown_model_pin_dropped(tmp_path):
    import sys, os
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run
    from solus.llm import WORKER_PREF

    script = [
        {"tool_calls": [("delegate_task", {
            "title": "t", "brief": "b", "model": "no-such-provider"})]},
        {"content": ""},
        {"content": "STATUS: DONE\nreport"},
    ]
    app, srv = make_app(tmp_path, script, two_providers=True)
    seen = []
    orig_chat = app._chat

    async def spy(*a, **k):
        seen.append(WORKER_PREF.get())
        return await orig_chat(*a, **k)
    app._chat = spy

    async def go():
        await app.handle({"text": "do it", "message_id": 1})
        for _ in range(400):
            row = app.store.tasks()[0]
            if row["status"] in ("done", "failed"):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("worker never finished")
    import asyncio
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    assert app.store.tasks()[0]["status"] == "done"
    assert "no-such-provider" not in seen   # invented entry dropped


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K']:
        monkeypatch.setenv(_v, "test-key")
