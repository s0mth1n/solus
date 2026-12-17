"""A stop that lands while a command is starting still stops it (12-18).

Measured on main: `/stop` sent just after a worker appeared, but before its
shell command had registered a pid, left the worker pending for 30.5s - until
`sleep 30` returned. The sweep could not kill a process that did not exist
yet, the command then started anyway, and the thread kept the subprocess
alive while py3.10's `wait_for` waited for the inner coroutine to finish
cancelling. The owner had been told it stopped.

The fix is not a shorter wait. Every stop bumps a generation; a command
records it before it exists and compares it once it is registered, and kills
itself if a stop overtook the start. These pin both halves: the command that
is overtaken dies, and the worker above it ends instead of running on.
"""
import asyncio
import os
import time

from solus import shellrun


def run(coro):
    return asyncio.run(coro)


def _alive(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


def test_a_command_overtaken_by_a_stop_kills_itself(tmp_path, monkeypatch):
    """The exact window: the stop happens after the command began starting
    and before it registered, which is what a sweep cannot see."""
    work = tmp_path / "work"
    data = tmp_path / "data"
    work.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    pid_file = work / "pid"
    out = open(work / "out", "w+")
    real_popen = shellrun.subprocess.Popen
    seen = {}

    def popen_then_stop(argv, **kw):
        p = real_popen(argv, **kw)
        seen["pid"] = p.pid
        # the stop lands here: after the process exists, before run()
        # registers it and checks the generation
        monkeypatch.setattr(shellrun, "_STOP_GEN", shellrun._STOP_GEN + 1)
        return p

    monkeypatch.setattr(shellrun.subprocess, "Popen", popen_then_stop)
    t0 = time.time()
    rc, note = shellrun.run(f"echo $$ > {pid_file}; sleep 30", str(work), 60,
                            out, net=False, sandbox=False, data_dir=str(data))
    took = time.time() - t0
    assert rc == 130, (rc, note)
    assert "stopped as it started" in note, note
    assert took < 5, f"took {took:.1f}s, so the command ran on"
    pid = seen.get("pid")
    assert pid and not _alive(pid), f"{pid} is still running"
    assert shellrun.running() == [], shellrun.running()


def test_the_worker_above_it_ends_instead_of_running_on(tmp_path):
    """The product half: the stop that used to leave the worker pending for
    30.5s now ends it, and the answer it would have produced never lands."""
    from test_core import make_app

    script = {
        "front": [
            {"tool_calls": [("delegate_task", {"title": "slow",
                                               "brief": "b"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell", {"command": "sleep 6"})]},
            {"content": "WORKER RESULT"},
        ],
    }
    app, srv = make_app(tmp_path, script)

    async def go():
        await app.handle({"text": "slow task", "message_id": 1})
        for _ in range(200):
            if app.workers:
                break
            await asyncio.sleep(0.01)
        task = next(iter(app.workers.values()))
        t0 = asyncio.get_running_loop().time()
        await app.handle({"text": "/stop", "message_id": 2})
        for _ in range(100):
            if task.done():
                break
            await asyncio.sleep(0.05)
        return task, asyncio.get_running_loop().time() - t0

    task, took = run(asyncio.wait_for(go(), timeout=60))
    assert task.done(), "the stop left the worker running"
    # The command is 6s long and the stop must land well inside that: the
    # worker's task ends when the thread returns, which is when the command
    # dies. Against the 30.5s measured when a stop let a 30s command run to
    # completion, this is the same check with a bound the test can afford.
    assert took < 6.5, f"the worker took {took:.1f}s to stop"
    assert not any("WORKER RESULT" in b for k, b in app.tg.sent
                   if k == "text")
    srv.stop()


def test_the_sweep_itself_announces_the_stop(tmp_path, monkeypatch):
    """The PRODUCER side: the sweep is kill_running, not a hand-set counter.

    The test above drives the consumer by setting _STOP_GEN itself, so a sweep
    that stopped announcing a stop would pass it - measured on main 06f71c0d:
    removing `_STOP_GEN += 1` from kill_running left both tests green. This one
    calls the real sweep in the same window (the process exists, run() has not
    registered it yet) and asserts the command dies anyway.
    """
    work = tmp_path / "work"
    data = tmp_path / "data"
    work.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    pid_file = work / "pid"
    out = open(work / "out", "w+")
    real_popen = shellrun.subprocess.Popen
    seen = {}

    def popen_then_sweep(argv, **kw):
        p = real_popen(argv, **kw)
        seen["pid"] = p.pid
        # the owner's /stop lands here: the real sweep, in the real window.
        # Nothing is registered yet, so it kills nothing and must still make
        # the command that is starting kill itself.
        seen["stopped"] = shellrun.kill_running()
        return p

    monkeypatch.setattr(shellrun.subprocess, "Popen", popen_then_sweep)
    t0 = time.time()
    rc, note = shellrun.run(f"echo $$ > {pid_file}; sleep 30", str(work), 60,
                            out, net=False, sandbox=False, data_dir=str(data))
    took = time.time() - t0
    assert seen.get("stopped") == 0, seen          # nothing to kill yet
    assert rc == 130, (rc, note)
    assert "stopped as it started" in note, note
    assert took < 5, f"took {took:.1f}s, so the sweep did not announce itself"
    pid = seen.get("pid")
    assert pid and not _alive(pid), f"{pid} is still running"
    assert shellrun.running() == [], shellrun.running()
