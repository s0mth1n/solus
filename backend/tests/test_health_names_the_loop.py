"""The health line names the loop, not the symptom.

The live box went deaf twice with a live event loop, a frozen pulse and a
climbing poll age, and nothing said which loop had stopped. The registry of
named tasks is memory inside the agent, so the agent writes what it knows to
the store and health reads it there. Three states have to be told apart: a
loop running, a loop that ended (with the time and the reason), and no
registry at all before the first boot.
"""

import asyncio
import fcntl
import json
import os
import sqlite3
import types

from solus import health as H
from solus.agent import Solus
from solus.store import Store

CONFIG = """\
deployment: "test"
telegram:
  enabled: false
  token_env: SOLUS_TG_TOKEN
  allowed_users: []
services:
  app_api: true
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: HEALTH_LOOP_TEST_KEY
    model: m1
paths:
  data: {data}
"""


def _cfg(tmp_path, data):
    os.environ["HEALTH_LOOP_TEST_KEY"] = "sk-loop-test-value"
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG.format(data=data))
    return str(p)


def _data(tmp_path, loops_state=None):
    """A data dir with the kv table health reads, and an optional registry."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    con = sqlite3.connect(data / "solus.db")
    con.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    if loops_state is not None:
        con.execute("INSERT INTO kv(k, v) VALUES ('loops_state', ?)",
                    (json.dumps(loops_state),))
    con.commit()
    con.close()
    return data


def _hold_lock(data):
    """A live process, from health's point of view: the lock is held."""
    f = open(data / "solus.lock", "w")
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def test_before_the_first_boot_there_is_no_registry_and_no_complaint(tmp_path):
    data = _data(tmp_path)
    h = H.health(_cfg(tmp_path, data), probe_telegram=False)
    assert h["loops"]["known"] is False
    assert "no loop registry yet" in H.render(h)
    assert not [p for p in h["problems"] if "loop" in p]


def test_every_loop_is_named_with_the_state_it_is_in(tmp_path):
    now = 1797460000.0
    data = _data(tmp_path, {"at": now,
                            "running": {"loop:alive": now,
                                        "loop:delivery": now,
                                        "loop:poll": now},
                            "ended": {}})
    h = H.health(_cfg(tmp_path, data), probe_telegram=False)
    line = [ln for ln in H.render(h).splitlines() if ln.startswith("loops:")][0]
    assert "alive running" in line
    assert "delivery running" in line
    assert "poll running" in line
    assert not [p for p in h["problems"] if "loop" in p]


def test_a_stopped_loop_is_named_with_its_time_and_reason(tmp_path):
    now = 1797460000.0
    data = _data(tmp_path, {
        "at": now,
        "running": {"loop:alive": now},
        "ended": {"loop:poll": {"at": now, "how": "returned", "err": ""}}})
    lock = _hold_lock(data)          # the process is up, and a loop is not
    try:
        h = H.health(_cfg(tmp_path, data), probe_telegram=False)
        text = H.render(h)
    finally:
        lock.close()
    # the per-loop line says which loop is not running
    line = [ln for ln in text.splitlines() if ln.startswith("loops:")][0]
    assert "poll STOPPED" in line
    assert "alive running" in line
    # and the detail line gives the time it stopped, not an age of a kv key
    detail = [ln for ln in text.splitlines()
              if ln.startswith("loop:") and "poll stopped at" in ln]
    assert detail, text
    assert "it returned, so it is not running any more" in detail[0]
    # a stopped loop while the process is up is a problem, named by loop
    problems = " ".join(h["problems"])
    assert "the poll loop stopped at" in problems


def test_a_loop_that_died_says_what_it_died_of(tmp_path):
    now = 1797460000.0
    data = _data(tmp_path, {
        "at": now, "running": {},
        "ended": {"loop:schedule": {"at": now, "how": "died",
                                    "err": "ValueError: bad cron"}}})
    lock = _hold_lock(data)
    try:
        h = H.health(_cfg(tmp_path, data), probe_telegram=False)
        text = H.render(h)
    finally:
        lock.close()
    assert "schedule STOPPED" in text
    assert "ValueError: bad cron" in text


def test_a_registry_that_is_not_the_shape_expected_does_not_raise(tmp_path):
    """A health check that throws when a loop is missing is worse than a
    stale line, so a corrupt value answers "no registry yet"."""
    data = _data(tmp_path)
    con = sqlite3.connect(data / "solus.db")
    con.execute("INSERT OR REPLACE INTO kv(k, v) VALUES ('loops_state', ?)",
                ("not json at all",))
    con.commit()
    con.close()
    h = H.health(_cfg(tmp_path, data), probe_telegram=False)
    assert h["loops"]["known"] is False
    assert "no loop registry yet" in H.render(h)


# ---- the agent's side: the registry is written down where health reads it

def _stub(store):
    stub = types.SimpleNamespace(store=store, _stopping=False)
    stub.trace = lambda *a, **k: None
    stub._loops_state_write = lambda: Solus._loops_state_write(stub)
    stub._task_stopped = lambda name, task: Solus._task_stopped(
        stub, name, task)
    return stub


async def _forever():
    await asyncio.sleep(3600)


def test_a_held_task_is_written_as_running_and_its_end_as_stopped(tmp_path):
    st = Store(str(tmp_path))
    stub = _stub(st)

    async def scenario():
        task = Solus._hold_task(stub, "loop:alive", _forever())
        state = json.loads(st.kv_get("loops_state"))
        assert "loop:alive" in state["running"]
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())
    state = json.loads(st.kv_get("loops_state"))
    assert state["running"] == {}
    assert state["ended"]["loop:alive"]["how"] == "cancelled"


def test_a_task_that_returns_is_recorded_as_returned(tmp_path):
    st = Store(str(tmp_path))
    stub = _stub(st)

    async def returns():
        return None

    loop = asyncio.new_event_loop()
    try:
        task = loop.create_task(returns())
        loop.run_until_complete(task)
    finally:
        loop.close()
    Solus._task_stopped(stub, "loop:poll", task)
    state = json.loads(st.kv_get("loops_state"))
    assert state["ended"]["loop:poll"]["how"] == "returned"
    assert state["ended"]["loop:poll"]["at"] > 0
