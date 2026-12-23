"""A stop with detached jobs behind it answers now, not in 3N seconds (12-18).

Row 137's second half. The start window was closed earlier (a command
overtaken by a stop kills itself); this is the window after it, and it was the
same 30 seconds in another place: `bgjob.stop` slept the whole grace period
after SIGTERM, and `stop_all` called it once per job in a loop. Ten detached
jobs therefore took /stop thirty seconds to answer, and every job after the
first kept running while the ones before it were waited on.

Measured on main before this change, real processes through the real app:
10 jobs, /stop answered at 30.02s, last process dead at 30.07s. One job:
3.006s. After: 0.01s and 0.06s for ten, and the single-job stop returns when
the process dies rather than when the grace expires.
"""
import asyncio
import os
import subprocess
import time

import pytest

from stick import bgjob

import waiting


def _dead(pattern: str) -> int:
    r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return len([p for p in r.stdout.split() if p.strip()])


def _start_jobs(tmp_path, n: int, tag: str) -> list:
    ids = []
    for i in range(n):
        rec = bgjob.start(f"sleep 31 # {tag}{i}", data_dir=str(tmp_path),
                          cwd=str(tmp_path), sandbox=False)
        assert rec.get("id"), rec
        ids.append(str(rec["id"]))
    # the processes exist before the stop: the point is stopping live work
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(bgjob.listing(str(tmp_path))) < n:
        time.sleep(0.02)
    return ids


def test_ten_jobs_stop_at_once(tmp_path):
    tag = f"t{os.getpid()}"
    ids = _start_jobs(tmp_path, 10, tag)
    assert _dead(f"sleep 31 # {tag}") >= 1
    t0 = time.monotonic()
    stopped = bgjob.stop_many(ids, data_dir=str(tmp_path))
    took = time.monotonic() - t0
    assert stopped == 10, stopped
    assert took < 1.5, f"stop_many took {took:.2f}s for ten jobs"
    assert _dead(f"sleep 31 # {tag}") == 0
    for jid in ids:
        assert bgjob.status(jid, data_dir=str(tmp_path))["status"] == "stopped"


def test_one_job_stops_when_the_process_does_not_when_the_grace_ends(tmp_path):
    tag = f"s{os.getpid()}"
    ids = _start_jobs(tmp_path, 1, tag)
    t0 = time.monotonic()
    res = bgjob.stop(ids[0], data_dir=str(tmp_path))
    took = time.monotonic() - t0
    assert res.get("stopped") is True, res
    # it used to sleep the full 3s grace before even looking
    assert took < 0.5, f"one job took {took:.2f}s to stop"
    assert _dead(f"sleep 31 # {tag}") == 0


def test_the_count_is_what_this_stop_stopped(tmp_path):
    """A job that had already ended is not counted as stopped by this stop:
    the number he reads is what this stop actually halted."""
    import signal
    tag = f"c{os.getpid()}"
    ids = _start_jobs(tmp_path, 2, tag)
    rows = bgjob._read_registry(str(tmp_path))
    os.killpg(int(rows[ids[1]]["pid"]), signal.SIGKILL)
    # IT ENDED ON ITS OWN BEFORE THE STOP - so wait until it has, rather than
    # for 0.3s (flaky, 1 of 16 runs on 12-20: the count came back 2 because
    # the killed child had not been reaped when the stop counted). The state
    # is "one of the two is gone", and a loaded runner takes longer than 0.3s
    # to reap it.
    waiting.until(lambda: _dead(f"sleep 31 # {tag}") == 1,
                  what="the killed job to be reaped")
    assert bgjob.stop_many(ids, data_dir=str(tmp_path)) == 1
    assert _dead(f"sleep 31 # {tag}") == 0


def test_a_stop_with_jobs_answers_the_owner_at_once(tmp_path):
    """The product half: the sentence he reads comes back now."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
    from test_core import make_app

    calls = [("start_command", {"command": f"sleep 31 # j{i}"})
             for i in range(4)]
    script = {"front": [{"tool_calls": calls}, {"content": "Started."}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        await app.handle({"text": "start them", "message_id": 1})
        for _ in range(600):
            if len(bgjob.listing(str(app.cfg.data_dir))) >= 4:
                break
            await asyncio.sleep(0.02)
        t0 = asyncio.get_running_loop().time()
        # THE PLAIN WORD, ON THE ONE STOP PATH (F, 12-21): a message that
        # names nothing runs stop_all(), the same sweep /stop ran, so the
        # background-command lane is included. This used to leave these four
        # jobs alive.
        await app.handle({"text": "stop", "message_id": 2})
        return asyncio.get_running_loop().time() - t0

    try:
        took = asyncio.run(go())
        assert took < 2.0, f"/stop took {took:.2f}s with four jobs"
        assert _dead("sleep 31 # j") == 0
    finally:
        srv.stop()


def test_a_plain_stop_takes_the_watches_and_the_jobs(tmp_path):
    """One stop path means one sweep: a bare "stop" cancels the live watch
    and kills the detached job, and says both.

    The watch cancel lived only in the plain branch, so moving bare "stop"
    onto stop_all() would have gained the jobs lane and lost the watches -
    the one lane where silence means a stream of messages he asked to stop.
    """
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
    from test_core import make_app

    tag = f"w{os.getpid()}"          # the file's own rule: one tag per worker
    script = {"front": [{"tool_calls": [
        ("start_command", {"command": f"sleep 31 # {tag}"})]},
        {"content": "Started."}]}
    app, srv = make_app(tmp_path, script)
    app.store.watch_add("https://example.com/price", "changed", None, 1800,
                        time.time() + 60)

    async def go():
        await app.handle({"text": "start it", "message_id": 1})
        for _ in range(400):
            if bgjob.listing(str(app.cfg.data_dir)):
                break
            await asyncio.sleep(0.02)
        await app.handle({"text": "stop", "message_id": 2})

    try:
        asyncio.run(go())
        assert _dead(f"sleep 31 # {tag}") == 0, (
            "the job outlived a plain stop")
        live = [w for w in app.store.watch_list() if w["active"]]
        assert live == [], f"the watch is still firing: {live}"
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "Stopped watching" in said, said
    finally:
        srv.stop()

def test_a_job_that_ended_on_its_own_is_not_in_the_count(tmp_path):
    """THE NUMBER AN EMERGENCY STOP MAY NOT OVERSTATE (#7 review, 12-20).

    The row built here is the shape the review named and that nothing in the
    tree builds: a job that finished on its own before the stop landed - its
    tracked pid dead, its sessions empty and complete, no process carrying its
    token. _verify_gone answers "gone" for it, and that answer is true, which
    is exactly why the count must not take it: this stop did not stop it.

    So the test asks the count, not the verification. The guard in stop_many
    that skips a job which was not alive, was not signalled and is not still
    carried is the only thing between this row and an inflated number; its
    canfail entry removes that guard and this test is what goes red.
    """
    proc = subprocess.Popen(["true"])
    got = bgjob._stat_fields(proc.pid)     # read while the process is still up
    proc.wait()
    assert got is not None, "the pid was gone before its start time was read"
    assert not os.path.exists(f"/proc/{proc.pid}"), \
        "the job's pid was still in /proc, so this is not a finished job"
    jid = "j-finished-on-its-own"
    row = {"id": jid, "command": "true", "pid": proc.pid,
           "token": f"finished{os.getpid()}", "status": "running",
           "leader_starttime": got[4], "leader_sid": 0, "leader_pgid": 0,
           "sessions": [], "sessions_complete": True,
           "mechanism": "session", "mechanism_reason": "",
           "created": time.time(), "cwd": str(tmp_path), "log": "",
           "exit_code": None}
    bgjob._write_registry(str(tmp_path), {jid: row})
    # the verification is not what is being tested, and it says the sandbox is
    # gone: without that, the row would be excluded for the other reason
    assert bgjob._verify_gone(row) == "gone"
    assert bgjob.stop_many([jid], data_dir=str(tmp_path)) == 0
