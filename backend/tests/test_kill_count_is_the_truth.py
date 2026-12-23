"""The stop's count is what stopped, not what it looked at (12-18).

`kill_running` did `n += 1` before the kill landed, so a command whose
process group was already gone - or one the kernel refused to signal - was
reported to the owner as stopped. "Stopped 1" for a command that is still
running is the one lie an emergency stop cannot afford, and it is the same
count the ported docstring forbids: "the number is what actually stopped,
not what was looked at".

Two directions are pinned here: a command that really dies is still counted,
and one whose kill cannot be confirmed is not counted and is named instead.
"""
import asyncio
import os

from stick import shellrun


def run(coro):
    return asyncio.run(coro)


def _alive(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


def _start(tmp_path):
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    pid_file = work / "pid"
    out = open(work / "out", "w+")
    task = asyncio.create_task(asyncio.to_thread(
        shellrun.run, f"echo $$ > {pid_file}; sleep 30", str(work), 60, out,
        net=False, sandbox=False, data_dir=str(data)))
    return task, pid_file


async def _wait_for_pid(pid_file, tries=200):
    for _ in range(tries):
        if pid_file.exists() and pid_file.read_text().strip():
            return int(pid_file.read_text().strip())
        await asyncio.sleep(0.05)
    return None


def test_a_kill_that_lands_is_counted(tmp_path):
    async def go():
        task, pid_file = _start(tmp_path)
        pid = await _wait_for_pid(pid_file)
        assert pid, "the command never started"
        killed = shellrun.kill_running()
        await asyncio.wait_for(task, timeout=15)
        return pid, killed

    pid, killed = run(go())
    assert killed == 1, killed
    assert not _alive(pid), f"{pid} is still running"
    assert shellrun.last_unstopped() == [], shellrun.last_unstopped()


def test_a_kill_the_kernel_refuses_is_not_counted(tmp_path, monkeypatch):
    """The lie: the group is gone, the process is not, and the old count said
    it stopped."""
    real = os.killpg

    def refuses(pid, sig):
        raise ProcessLookupError(pid)

    async def go():
        task, pid_file = _start(tmp_path)
        pid = await _wait_for_pid(pid_file)
        assert pid, "the command never started"
        monkeypatch.setattr(shellrun.os, "killpg", refuses)
        killed = shellrun.kill_running()
        # the command is still alive, so it is not stopped
        still = _alive(pid)
        monkeypatch.setattr(shellrun.os, "killpg", real)
        os.killpg(pid, 9)              # clean up what the test kept alive
        await asyncio.wait_for(task, timeout=15)
        return pid, killed, still

    pid, killed, still = run(go())
    assert still, f"{pid} died, so this test proved nothing"
    assert killed == 0, f"counted {killed} while the command was still running"
    assert shellrun.last_unstopped() == [pid], shellrun.last_unstopped()


def test_the_owner_is_told_when_a_command_would_not_stop(tmp_path, monkeypatch):
    """The count is honest and so is the sentence: he hears about the one
    that would not die instead of reading it as stopped."""
    from test_core import make_app

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    monkeypatch.setattr(shellrun, "kill_running", lambda: 0)
    monkeypatch.setattr(shellrun, "last_unstopped", lambda: [424242])

    async def go():
        # the plain word, on the one stop path (F, 12-21): a message that
        # names nothing runs stop_all(), so the count and the sentence about
        # a process that would not die are the same as /stop's
        await app.handle({"text": "stop", "message_id": 1})

    run(go())
    said = [b for k, b in app.tg.sent if k == "text"]
    assert any("would not stop" in b for b in said), said
    srv.stop()
