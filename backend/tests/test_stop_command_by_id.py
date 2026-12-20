"""Stopping a background command by id really stops it, off the loop.

Board row 7's complaint was that stubbing the stop functions left the test
green. stop_all is pinned now (tests/test_stop_is_a_real_stop.py); this is the
other stop path, the one that names a single detached job:
tools._stop_command -> bgjob.stop.

Two properties, both taken from NousResearch/hermes-agent
gateway/stop_processes.py (MIT):
- stopped_reply: what he is told is what actually happened, so the process has
  to be gone, not merely asked to go.
- stop_chat_processes: the kill runs off the event loop, because it waits out
  a stop grace period - and a stop that freezes the app is a stop he cannot
  watch.
"""
import asyncio
import os
import time
import types

from solus import bgjob, tools
from test_core import make_app, run


def _running_job(tmp_path):
    # the job's own folder is not the app's data folder: a command whose cwd
    # covers the store is refused by the start guard (newer main), and that
    # refusal is a different row's business
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    rec = bgjob.start("sleep 30", data_dir=str(data), cwd=str(work))
    jid = rec["id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        st = bgjob.status(jid, data_dir=str(data))
        if st.get("status") == "running" and st.get("pid"):
            row = bgjob._read_registry(str(data)).get(str(jid)) or {}
            return (jid, int(st["pid"]), str(row.get("token") or ""),
                    str(data))
        time.sleep(0.05)
    raise AssertionError("the job never started")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_stopping_a_job_by_id_ends_the_process(tmp_path):
    """The pin the row was missing: the id path stops the process. With
    bgjob.stop stubbed to a no-op this reds, which is exactly what the old
    test could not do."""
    app, srv = make_app(tmp_path, [])
    jid, pid, token, data = _running_job(tmp_path)
    # the id path stops the job in the folder the turn's ctx names, so the
    # ctx here points at the folder the job really lives in
    ctx = types.SimpleNamespace(
        cfg=types.SimpleNamespace(data_dir=data))
    try:
        out = run(tools._stop_command({"id": jid}, ctx, app))
    finally:
        srv.stop()
    assert "error" not in str(out).lower(), out
    # bgjob's own liveness test: our token in the process's command line. A
    # killed job is a zombie until it is reaped, and a zombie still answers
    # os.kill(pid, 0) - the token is what distinguishes "our job is running"
    # from "the number exists".
    deadline = time.time() + 5
    while time.time() < deadline and bgjob._alive(pid, token):
        time.sleep(0.05)
    assert not bgjob._alive(pid, token), (
        f"the job's process {pid} is still running")


def test_the_stop_by_id_does_not_freeze_the_loop(tmp_path, monkeypatch):
    """Off the loop. bgjob.stop waits out its grace period; done on the loop
    it holds every other task, including the app's own replies, for as long
    as the job takes to die. A slow stop here stands in for that wait so the
    assertion does not depend on how fast a real process dies."""
    app, srv = make_app(tmp_path, [])
    jid, _pid, _tok, data = _running_job(tmp_path)
    ctx = types.SimpleNamespace(
        cfg=types.SimpleNamespace(data_dir=data))

    def slow_stop(*a, **k):
        time.sleep(0.4)          # the grace period, in miniature
        return {"found": True, "status": "stopped"}

    monkeypatch.setattr(bgjob, "stop", slow_stop)

    async def go():
        started = time.monotonic()

        async def probe():
            await asyncio.sleep(0.05)
            return time.monotonic() - started

        p = asyncio.create_task(probe())
        await tools._stop_command({"id": jid}, ctx, app)
        stop_done = time.monotonic() - started
        return await p, stop_done

    try:
        probe_done, stop_done = run(go())
    finally:
        srv.stop()
        # THE JOB IS REALLY STOPPED HERE (12-20). The stop above was a stub,
        # so nothing killed it: the job ran on until the test ended, and now
        # that a sandboxed child carries the suite's tag (#269) the autouse
        # guard can see it and fails the test for the leftover.
        monkeypatch.undo()
        bgjob.stop(jid, data_dir=data, grace=1.0)
    assert probe_done < stop_done, (
        "the loop was held for the whole stop: probe %.2fs, stop %.2fs"
        % (probe_done, stop_done))
