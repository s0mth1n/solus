"""Stop means stop: the command that is running is killed, not abandoned.

An approved command runs in a thread, and cancelling the task does not
interrupt a thread: the subprocess kept running until its own timeout after
the owner had said stop (12-17).
"""
import asyncio
import os

import pytest

from stick import shellrun


def run(coro):
    return asyncio.run(coro)


def _alive(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


def test_a_stop_kills_the_command_that_is_running(tmp_path):
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    pid_file = work / "pid"
    out = open(work / "out", "w+")
    cmd = f"echo $$ > {pid_file}; sleep 30"

    async def go():
        task = asyncio.create_task(asyncio.to_thread(
            # data_dir is required now, and it is NOT the cwd: a command
            # whose folder covers the store is refused by the guard (12-17)
            shellrun.run, cmd, str(work), 60, out, net=False,
            sandbox=False, data_dir=str(data)))
        for _ in range(100):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            await asyncio.sleep(0.05)
        pid = int(pid_file.read_text().strip())
        assert shellrun.running() == [pid], shellrun.running()
        killed = shellrun.kill_running()
        rc, _note = await asyncio.wait_for(task, timeout=15)
        return pid, killed, rc

    pid, killed, rc = run(go())
    assert killed == 1, killed
    assert rc != 0, rc                    # it did not finish its sleep
    assert not _alive(pid), f"{pid} is still running"
    assert shellrun.running() == []


def test_the_owners_stop_kills_it_too(tmp_path, monkeypatch):
    """`/stop` and the app's stop go through stop_all, so the kill lives
    there rather than in a corner the owner cannot reach."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    calls = []
    monkeypatch.setattr(shellrun, "kill_running",
                        lambda: calls.append(1) or 2)

    async def go():
        await app.stop_all()
    run(go())
    assert calls == [1], calls
    srv.stop()
