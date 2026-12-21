"""A stop reaches the command, not only the task (12-18).

Row 137's third form, and the worst one: the natural stop cancelled the
asyncio task, said "Stopped: slow.", and the `sleep 30` it had started was
still running - a cancelled task does not interrupt the thread a command runs
in. Measured before: reply at 0.01s, worker task done at 0.06s, two processes
(sh + sleep) still alive. "never mind" did not even stop the task: the worker
ran the full 30.12s and then delivered a result he had withdrawn.

The kill is per task (kill_scope), never a blanket sweep: "stop the weather
one, keep bitcoin" has to stay true, so stopping one task must not stop
another's command.
"""
import asyncio
import os
import subprocess
import threading
import time

import pytest

from solus import shellrun
from test_core import make_app


def _alive(pid: int) -> bool:
    """A pid from the command registry: does its process still exist?

    Asked of /proc, not of pgrep - the shell drops a `# comment` before exec,
    so the child's own command line is not the string that was run.
    """
    return os.path.exists(f"/proc/{int(pid)}")


def _left_behind(grace: float = 10.0) -> list:
    """Processes still carrying this test's tag after a short grace.

    THE REGISTRY IS NOT THE PROCESS TREE (12-20). `shellrun.running()` lists
    what the app registered, and the stop's own count comes from the same
    place: `_kill_pids` counts a pid as stopped when `_LIVE` no longer holds
    it, without killing anything, and `run()` pops that entry in a `finally`
    that also runs when its wait timed out. On the runner a stop reported
    "n=1" and left a bwrap with its `sleep 30` alive - invisible to an
    assertion that only asks about the registered pids, and caught a second
    later as a teardown error instead of a failed stop.

    So the question here is the kernel's: is any process of this test's tag
    still alive? It is the same question the suite's teardown asks, asked
    where a failure names the stop rather than the fixture. The grace is the
    teardown's own, so a sandbox that is still going down is not called a
    leak - and it is 10s, not 1s (flaky, 1 of 16 runs on 12-20: a bwrap was
    still going down a second after the stop and the assertion called it a
    leak). The wait polls, so a sandbox that goes down in 40ms costs 40ms.

    WHAT THIS CANNOT TELL APART (review 12-20): the question is "anything
    carrying this tag", not "anything the stopped task started". A test in
    this file that legitimately keeps a second process alive at the assertion
    - a detached job it means to inspect, a server it started itself - would
    red here with a message blaming the stop. That is the safe direction (it
    fails loudly instead of missing a leak), and it is not the shape today:
    the only child any of these tests has is the command under test. A test
    that needs a live neighbour must give that neighbour a different tag, not
    widen this assertion.
    """
    import host_guard as _hg
    tag = os.environ.get(_hg.TAG_VAR, "")
    if not tag:
        return []
    left = _hg.tagged(tag)
    deadline = time.monotonic() + grace
    while left and time.monotonic() < deadline:
        time.sleep(0.05)
        left = _hg.tagged(tag)
    return [f"{pid} {_hg._cmdline(pid)}" for pid in left]


def _script(tag: str, title: str = "slow"):
    return {"front": [{"tool_calls": [("delegate_task", {"title": title,
                                                         "brief": "b"})]},
                      {"content": "On it."}],
            "worker": [{"tool_calls": [("shell",
                                        {"command": f"sleep 30 # {tag}"})]},
                       {"content": "WORKER RESULT"}]}


async def _wait_command(seconds=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        if shellrun.running():
            return True
        await asyncio.sleep(0.02)
    return False


async def _wait_done(task, seconds=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        if task.done():
            return True
        await asyncio.sleep(0.01)
    return task.done()


def test_kill_scope_leaves_the_other_task_alone(tmp_path):
    """Two tasks, two commands; stop one, the other keeps running."""
    out = open(tmp_path / "o", "w+")

    def go(scope):
        shellrun.run(f"sleep 30 # {scope}", str(tmp_path), 60, out,
                     sandbox=False, data_dir=str(tmp_path), scope=scope)

    for scope in ("task:1", "task:2"):
        threading.Thread(target=go, args=(scope,), daemon=True).start()
    deadline = time.time() + 10
    while time.time() < deadline and len(shellrun.running()) < 2:
        time.sleep(0.02)
    pids = shellrun.running()
    assert len(pids) == 2, pids
    scoped = dict(shellrun._SCOPE)
    mine = [p for p, tag in scoped.items() if tag == "task:1"]
    other = [p for p, tag in scoped.items() if tag == "task:2"]
    assert len(mine) == 1 and len(other) == 1, scoped
    assert shellrun.kill_scope("task:1") == 1
    assert not _alive(mine[0]), "the stopped task's command is still running"
    assert _alive(other[0]), "the other task's command was killed"
    shellrun.kill_scope("task:2")


def test_the_natural_stop_kills_the_command(tmp_path):
    tag = f"nat{os.getpid()}"
    app, srv = make_app(tmp_path, _script(tag))

    async def flow():
        await app.handle({"text": "slow task", "message_id": 1})
        assert await _wait_command(), "the command never started"
        task = next(iter(app.workers.values()))
        pids = list(shellrun.running())
        t0 = asyncio.get_running_loop().time()
        await app.handle({"text": "stop the slow task", "message_id": 2})
        took = asyncio.get_running_loop().time() - t0
        assert await _wait_done(task), "the task is still running"
        return took, pids

    try:
        took, pids = asyncio.run(flow())
        assert took < 2.0, f"the stop took {took:.2f}s"
        assert pids and not any(_alive(p) for p in pids), \
            "the command outlived the stop"
        left = _left_behind()
        assert left == [], (
            "the stop left a process behind, so it reached the command it "
            "tracked and not the sandbox around it: " + "; ".join(left))
    finally:
        srv.stop()


def test_never_mind_stops_the_work_and_says_what_it_stopped(tmp_path):
    tag = f"nm{os.getpid()}"
    app, srv = make_app(tmp_path, _script(tag))

    async def flow():
        await app.handle({"text": "slow task", "message_id": 1})
        assert await _wait_command(), "the command never started"
        task = next(iter(app.workers.values()))
        pids = list(shellrun.running())
        await app.handle({"text": "never mind", "message_id": 2})
        assert await _wait_done(task), "the withdrawn ask kept running"
        await asyncio.sleep(0.3)
        return pids

    try:
        pids = asyncio.run(flow())
        assert pids and not any(_alive(p) for p in pids)
        left = _left_behind()
        assert left == [], (
            "the stop left a process behind, so it reached the command it "
            "tracked and not the sandbox around it: " + "; ".join(left))
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "slow" in said, said          # it names what it stopped
        assert "WORKER RESULT" not in said, said
    finally:
        srv.stop()


def test_a_cancelled_schedule_stops_the_run_that_is_going(tmp_path):
    """/unschedule used to stop only the next fire; the run in flight kept
    working and delivering, which reads exactly like the cancel not working."""
    tag = f"sch{os.getpid()}"
    app, srv = make_app(tmp_path, _script(tag))

    async def flow():
        await app.handle({"text": "slow task", "message_id": 1})
        assert await _wait_command(), "the command never started"
        task = next(iter(app.workers.values()))
        tid = next(iter(app.workers))
        sid = app.store.schedule_add(0, time.time() + 3600, "a check",
                                     cron="0 9 * * *")
        app._schedule_task[sid] = tid
        pids = list(shellrun.running())
        # THE KEPT HANDLER (F, 12-21): the plain door for an unschedule is a
        # card, and this test's subject is that a cancelled job's run stops,
        # not the card.
        await app._command(f"/unschedule {sid}", {"message_id": 2})
        assert await _wait_done(task), "the cancelled job's run is still going"
        return pids

    try:
        pids = asyncio.run(flow())
        assert pids and not any(_alive(p) for p in pids)
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "stopped too" in said, said
    finally:
        srv.stop()


def test_a_watch_cancelled_mid_check_does_not_speak(tmp_path, monkeypatch):
    """The fetch is where the seconds go; a cancel during it must not be
    followed by one more message."""
    from solus import egress

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})

    class _Resp:
        def __init__(self, text):
            self.status_code = 200
            self.text = text

    async def flow():
        wid = app.store.watch_add("https://example.com/x", "changed", None,
                                  300, time.time())
        row = next(r for r in app.store.watch_list() if r["id"] == wid)
        # first check stores the baseline and says nothing
        calls = []

        async def fetch_baseline(*a, **k):
            calls.append("baseline")
            return _Resp("one")

        monkeypatch.setattr(egress, "guarded_get", fetch_baseline)
        await app._check_watch(dict(row), now=time.time())
        before = len(app.tg.sent)

        async def fetch_then_cancel(*a, **k):
            calls.append("cancelled fetch")
            app.store.watch_cancel(wid)     # he says "stop watching" mid-fetch
            return _Resp("two")

        monkeypatch.setattr(egress, "guarded_get", fetch_then_cancel)
        row = next(r for r in app.store.watch_list() if r["id"] == wid)
        await app._check_watch(dict(row), now=time.time() + 400)
        return before, calls

    try:
        before, calls = asyncio.run(flow())
        assert calls == ["baseline", "cancelled fetch"], calls
        assert len(app.tg.sent) == before, "a cancelled watch still spoke"
    finally:
        srv.stop()
