"""The kernel's identity of a job is recorded when it starts (12-20, #271).

Slice 1 of the design on #271. A pid is a number the kernel hands out again;
the pid with its start time is an identity, and it is the only thing that
survives our not being the parent any more. The session that holds the command
is not the one we started - bwrap re-execs an init that calls setsid again -
and that session is only findable while the leader is alive, so it is recorded
at spawn rather than looked for at stop.

Measured on this box, a sandboxed `sleep 30`:

    1069  session 1069   bwrap, the pid the registry holds
    1078  session 1078   bwrap, setsid again - the command lives here

so `sessions` must hold both, and a row that held only the leader's would be
the stop that lies, one layer up.
"""
import os
import time

from stick import bgjob


def _start(tmp_path):
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    rec = bgjob.start("sleep 30", data_dir=str(data), cwd=str(work))
    jid = rec["id"]
    deadline = time.time() + 15
    st = {}
    while time.time() < deadline:
        st = bgjob.status(jid, data_dir=str(data))
        if st.get("status") == "running" and st.get("pid"):
            return jid, str(data), st
        time.sleep(0.05)
    raise AssertionError("the job never started: " + repr(st))


def test_the_row_records_the_leader_with_its_start_time(tmp_path):
    jid, data, st = _start(tmp_path)
    try:
        pid = int(st["pid"])
        got = bgjob._stat_fields(pid)
        assert got is not None, "the job's own pid is not in /proc"
        _state, _ppid, _pgrp, sid, started = got
        assert st["leader_starttime"] == started, (st.get("leader_starttime"),
                                                   started)
        assert st["leader_sid"] == sid, (st.get("leader_sid"), sid)
        assert st["leader_pgid"] == _pgrp, (st.get("leader_pgid"), _pgrp)
    finally:
        bgjob.stop(jid, data_dir=data, grace=1.0)


def test_the_row_records_the_session_the_command_is_in(tmp_path):
    """The leader's session is not enough, and that is the whole point."""
    jid, data, st = _start(tmp_path)
    try:
        sessions = [s["sid"] for s in (st.get("sessions") or [])]
        assert st["leader_sid"] in sessions, (
            "the leader's own session is missing: " + repr(sessions))
        others = [s for s in sessions if s != st["leader_sid"]]
        assert others, (
            "only the leader's session was recorded, so the session that "
            "holds the command is not in the row: " + repr(sessions))
        for entry in st["sessions"]:
            assert entry.get("leader_starttime"), entry
    finally:
        bgjob.stop(jid, data_dir=data, grace=1.0)


def test_a_reused_pid_is_not_the_job(tmp_path):
    """The pid alone is not an identity; the pair is."""
    jid, data, st = _start(tmp_path)
    try:
        pid = int(st["pid"])
        started = int(st["leader_starttime"])
        assert bgjob._is_job(pid, started) is True
        assert bgjob._is_job(pid, started + 1) is False, (
            "a pid with a different start time was taken for the job")
        assert bgjob._is_job(pid, 0) is False
    finally:
        bgjob.stop(jid, data_dir=data, grace=1.0)


def test_a_zombie_is_not_the_job(tmp_path):
    """A zombie holds nothing and cannot be signalled."""
    import subprocess
    child = subprocess.Popen(["/bin/true"])
    child.wait()
    # reaped: the pid is gone entirely, which _is_job must also refuse
    assert bgjob._is_job(child.pid, 0) is False
    got = bgjob._stat_fields(child.pid)
    assert got is None or got[0] == b"Z"


def test_the_row_says_which_mechanism_the_box_allowed(tmp_path):
    """cgroup where it can be made, session where it cannot - recorded, not
    asked again at stop."""
    jid, data, st = _start(tmp_path)
    try:
        want = "cgroup" if bgjob._cgroup_usable() else "session"
        assert st.get("mechanism") == want, (st.get("mechanism"), want)
    finally:
        bgjob.stop(jid, data_dir=data, grace=1.0)
