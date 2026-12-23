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

from stick import health as H
from stick.agent import Stick
from stick.store import Store

CONFIG = """\
deployment: "test"
telegram:
  enabled: false
  token_env: STICK_TG_TOKEN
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
    """A live process, from health's point of view: the lock is held.

    WHEN THIS PROCESS ALREADY HOLDS IT (12-19) the flock below blocks, because
    the store takes solus.lock itself when it opens for writing and the tests
    here open one. That is the condition this helper exists to create, so it
    returns a handle that closes cleanly rather than failing the test it is
    setting up.
    """
    f = open(data / "solus.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return f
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
    stub._loops_state_write = lambda: Stick._loops_state_write(stub)
    stub._task_stopped = lambda name, task, oneshot=False: Stick._task_stopped(
        stub, name, task, oneshot)
    stub.LOOPS_STATE_MAX = Stick.LOOPS_STATE_MAX
    return stub


async def _forever():
    await asyncio.sleep(3600)


def test_a_held_task_is_written_as_running_and_its_end_as_stopped(tmp_path):
    st = Store(str(tmp_path))
    stub = _stub(st)

    async def scenario():
        task = Stick._hold_task(stub, "loop:alive", _forever())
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
    Stick._task_stopped(stub, "loop:poll", task)
    state = json.loads(st.kv_get("loops_state"))
    assert state["ended"]["loop:poll"]["how"] == "returned"
    assert state["ended"]["loop:poll"]["at"] > 0


# ---- the states the gate proved were unheld

def test_a_stuck_loop_is_named_from_the_flag_the_agent_writes(tmp_path):
    """The stall watch writes `loop_stuck:<bare name>`; the registry names
    the loop `loop:<name>`. Comparing them raw meant STUCK never rendered."""
    now = 1797460000.0
    data = _data(tmp_path, {"at": now, "running": {"loop:schedule": now},
                            "ended": {}})
    con = sqlite3.connect(data / "solus.db")
    con.execute("INSERT INTO kv(k, v) VALUES ('loop_stuck:schedule', ?)",
                ("no turn for 300s",))
    con.commit()
    con.close()
    h = H.health(_cfg(tmp_path, data), probe_telegram=False)
    text = H.render(h)
    line = [ln for ln in text.splitlines() if ln.startswith("loops:")][0]
    assert "schedule STUCK" in line, text
    assert "loop:      schedule stuck: no turn for 300s" in text


def test_a_stopped_loop_is_not_a_problem_when_the_process_is_down(tmp_path):
    """The process is down: there are no loops to be stopped, so the line
    says what the last run recorded and no problem is raised for it."""
    now = 1797460000.0
    data = _data(tmp_path, {"at": now, "running": {},
                            "ended": {"loop:poll": {"at": now,
                                                    "how": "returned",
                                                    "err": ""}}})
    h = H.health(_cfg(tmp_path, data), probe_telegram=False)
    assert h["process"]["state"] == "down"
    assert not [p for p in h["problems"] if "loop" in p]
    assert "poll STOPPED" in H.render(h)


def test_a_replacement_started_before_the_old_task_ends_keeps_it_running(tmp_path):
    """Start a new task for a name before the old one has finished: the old
    task's end must not pop the replacement or write an end for the name, or
    health says STOPPED about a loop that is running."""
    st = Store(str(tmp_path))
    stub = _stub(st)
    stub.LOOPS_STATE_MAX = Stick.LOOPS_STATE_MAX

    async def scenario():
        old = Stick._hold_task(stub, "loop:watch", _forever())
        new = Stick._hold_task(stub, "loop:watch", _forever())
        old.cancel()
        try:
            await old
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        # read it while the replacement is still running: asyncio.run cancels
        # whatever is left when the loop closes, and that end is real
        state = json.loads(st.kv_get("loops_state"))
        assert "loop:watch" in state["running"]
        assert "loop:watch" not in state["ended"]
        assert stub.__dict__["_named_tasks"]["loop:watch"] is new
        new.cancel()
        try:
            await new
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())


def test_an_end_that_lands_before_a_restart_is_cleared_by_the_start(tmp_path):
    st = Store(str(tmp_path))
    stub = _stub(st)
    stub.LOOPS_STATE_MAX = Stick.LOOPS_STATE_MAX

    async def scenario():
        old = Stick._hold_task(stub, "loop:watch", _forever())
        old.cancel()
        try:
            await old
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert "loop:watch" in json.loads(st.kv_get("loops_state"))["ended"]
        new = Stick._hold_task(stub, "loop:watch", _forever())
        state = json.loads(st.kv_get("loops_state"))
        assert "loop:watch" in state["running"]
        assert "loop:watch" not in state["ended"]
        new.cancel()
        try:
            await new
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())


def test_the_write_guard_swallows_a_store_that_raises_anything(tmp_path):
    """The guard is for every failure, not one class of it: a store that
    raises must not be able to stop a loop."""
    st = Store(str(tmp_path))
    stub = _stub(st)
    traced = []
    stub.trace = lambda event, **kw: traced.append((event, kw))

    def boom(*a, **k):
        raise RuntimeError("the store is gone")

    st.kv_set = boom
    Stick._loops_state_write(stub)          # must not raise
    assert [e for e, _ in traced] == ["loops_state_unsaved"]
    assert traced[0][1]["err"] == "RuntimeError"


def test_a_state_that_will_not_fit_is_said_not_cut(tmp_path):
    """Slicing json at a byte offset stores something that cannot be read
    back, and health would answer "no registry yet" instead of saying the
    registry was too big to write."""
    st = Store(str(tmp_path))
    stub = _stub(st)
    stub.LOOPS_STATE_MAX = 60
    stub.__dict__["_loop_ends"] = {
        "loop:l%02d" % i: {"at": 1797460000.0 + i, "how": "returned",
                           "err": ""} for i in range(30)}
    Stick._loops_state_write(stub)
    state = json.loads(st.kv_get("loops_state"))     # it is still json
    assert state.get("overflow")
    h = H.health(_cfg(tmp_path, tmp_path), probe_telegram=False)
    assert "too big to write" in H.render(h)


# ---- the one semantic choice the merge made: a startup step is not a loop

def test_a_oneshot_startup_step_that_finishes_is_not_a_stopped_loop(tmp_path):
    """`startup:mcp` is a startup step, not a loop: its normal return is its
    end. Without the oneshot flag every boot that finishes the MCP start
    would leave an ended task behind and the health line would report a
    stopped loop, and a problem line, for a box that is working."""
    st = Store(str(tmp_path))
    stub = _stub(st)
    traced = []
    stub.trace = lambda event, **kw: traced.append((event, kw))

    async def startup():
        return None

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        task = Stick._hold_task(stub, "startup:mcp", startup(), oneshot=True)
        loop.run_until_complete(task)
    finally:
        loop.close()
        asyncio.set_event_loop(None)

    events = [e for e, _ in traced]
    assert "task_finished" in events, events
    assert "task_returned" not in events, events
    state = json.loads(st.kv_get("loops_state") or "{}")
    assert "startup:mcp" not in (state.get("ended") or {})
    assert "startup:mcp" not in (state.get("running") or {})

    # and the line a person reads says nothing about it, with the box up
    lock = _hold_lock(tmp_path)
    try:
        h = H.health(_cfg(tmp_path, tmp_path), probe_telegram=False)
        text = H.render(h)
    finally:
        lock.close()
    assert "startup:mcp" not in text, text
    assert not [ln for ln in text.splitlines() if ln.startswith("loop:")], text
    assert not [p for p in h["problems"] if "loop" in p], h["problems"]
