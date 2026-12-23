"""A stop takes the whole sandbox, not only the pid it tracks (12-20, #271).

bgjob.start records one pid. That process runs with --new-session, and the
sandbox's own init sits in a session of its own, so a stop that kills only the
recorded pid can report "stopped" while the command keeps running: measured
with a `sleep 30` job, the token was on pid 1417 before the stop and on 1418
and 1439 after it, both in pgrp 1418, and the row said stopped throughout.

That shape is intermittent - two runs in a row showed it and twenty later runs
did not - which is exactly why the fix is a sweep rather than a tighter kill:
the token is in every one of those command lines (it is what bgjob._alive
reads), so scanning /proc for it makes the outcome independent of the timing
that decides which process is left holding the sandbox.

Two tests, and the second is the canfail. The middle one is deterministic on
purpose: it puts a process in its own session carrying the job's token, which
is what the sandbox's init is, and asserts the stop takes it. Waiting on the
real one to appear would be waiting on a race.
"""
import os
import signal
import subprocess
import sys
import time
import uuid

from stick import bgjob


def _scan(token: str) -> list:
    """Every pid on the box whose command line carries this job's token.

    Written here rather than borrowed from the module under test: the canfail
    neuters the module's own scan, and a check that used it would agree with
    the thing it is checking.
    """
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/" + name + "/cmdline", "rb") as f:
                if token.encode() in f.read():
                    found.append(int(name))
        except OSError:
            continue
    return found


def _kill(pid: int) -> None:
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _start(tmp_path, command="sleep 30", sandbox=True):
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    rec = bgjob.start(command, data_dir=str(data), cwd=str(work),
                      sandbox=sandbox)
    jid = rec["id"]
    deadline = time.time() + 15
    st = {}
    while time.time() < deadline:
        st = bgjob.status(jid, data_dir=str(data))
        if st.get("status") == "running" and st.get("pid"):
            return jid, str(data), str(st.get("token") or ""), int(st["pid"])
        time.sleep(0.05)
    raise AssertionError("the job never started: " + repr(st))


def test_a_stop_leaves_nothing_carrying_the_token(tmp_path):
    jid, data, token, pid = _start(tmp_path)
    try:
        assert _scan(token), "nothing was running to stop"
        bgjob.stop(jid, data_dir=data, grace=1.0)
        assert _scan(token) == [], "the stop reported stopped with the job alive"
        assert not bgjob._alive(pid, token), "the registered pid is still there"
    finally:
        for stray in _scan(token):
            _kill(stray)


def test_a_stop_takes_a_process_that_carries_the_token_in_its_own_session(
        tmp_path):
    """The sandbox's init, as a stand-in that does not race.

    A process in its own session carrying the token is what is left behind
    when the recorded pid is killed, so the stop has to reach it. It is
    started here rather than waited for, because the real one appears on some
    runs and not others.
    """
    jid, data, token, _pid = _start(tmp_path)
    stray = subprocess.Popen(["/bin/sh", "-c", "sleep 30", token],
                             start_new_session=True)
    try:
        assert stray.pid in _scan(token), "the stand-in does not carry the token"
        bgjob.stop(jid, data_dir=data, grace=1.0)
        assert _scan(token) == [], (
            "a process in its own session carrying the token outlived the "
            "stop: the sandbox's own init is that shape")
    finally:
        _kill(stray.pid)
        stray.wait(timeout=10)
        for left in _scan(token):
            _kill(left)


def test_without_the_token_sweep_it_outlives_the_stop(tmp_path, monkeypatch):
    """The canfail: neuter the sweep and the same process keeps running."""
    jid, data, token, _pid = _start(tmp_path)
    stray = subprocess.Popen(["/bin/sh", "-c", "sleep 30", token],
                             start_new_session=True)
    # PATCH WHAT THE STOP CALLS (12-20, review). The sweep moved from
    # _carriers to _carriers_settled/_scan_tokens, so patching _carriers left
    # the sweep running and this canfail proved nothing: it passed for the
    # reason the test above passes. The scan is the one place the token is
    # looked for, so neutering it is neutering the sweep.
    monkeypatch.setattr(bgjob, "_scan_tokens",
                        lambda tokens: {t: [] for t in tokens if t})
    try:
        bgjob.stop(jid, data_dir=data, grace=1.0)
        assert _scan(token), (
            "the process died with the sweep neutered, so the test above is "
            "not measuring the sweep")
    finally:
        monkeypatch.undo()
        _kill(stray.pid)
        stray.wait(timeout=10)
        for left in _scan(token):
            _kill(left)


def _lives(pid: int) -> bool:
    """Is that process still running, rather than a zombie waiting to be reaped?

    A KILLED CHILD OF THIS TEST KEEPS ITS /proc ENTRY (12-21). os.path.exists
    answers "yes" for a process this test started and has not waited on, so an
    assertion built on it passed while the process it asked about was already
    dead - the wrong direction for a test about a stop that leaves nothing.
    """
    got = bgjob._stat_fields(int(pid))
    return bool(got) and got[0] != b"Z"


def _built_row(data, jid, sessions):
    """A row as the stop reads it, for the shapes a race will not make.

    The pid is one that cannot be alive, so the stop's first sample says this
    job was not running and the question under test is the sweep's alone.
    """
    return {
        "id": jid,
        "command": "sleep 30",
        "cwd": str(data),
        "log": os.path.join(str(data), "bg", jid + ".log"),
        "exit_file": os.path.join(str(data), "bg", jid + ".exit"),
        "task": None,
        "started": time.time() - 3,
        "status": "running",
        "token": bgjob.MARKER + jid,
        "sandboxed": True,
        "confinement": "bwrap",
        "sandbox_reason": "",
        "pid": 999999,
        "leader_starttime": 1,
        "sessions": sessions,
        "sessions_complete": True,
        "mechanism": "session",
    }


def test_a_reused_session_id_is_not_signalled(tmp_path):
    """A session id the kernel handed out again is not the job's to kill.

    THE START TIME IS WHAT MAKES THE ID THE JOB'S (12-21, review of #466).
    `started >= leader_starttime` excludes a process that predates the job; it
    does not exclude a session id that was reused later, and the sweep this
    PR adds KILLS what it finds. A stop that reaches outside the job is worse
    than the leak it fixes, so the row's recorded start time is checked
    against the leader that holds the id now.

    The stand-in is a real session leader whose recorded start time is five
    ticks earlier than it really is, which is what a reused id looks like from
    the row: the id is the job's only while the leader still carries the
    recorded start time.
    """
    data = tmp_path / "data"
    data.mkdir()
    standin = subprocess.Popen(["/bin/sh", "-c", "sleep 30"],
                               start_new_session=True)
    try:
        got = bgjob._stat_fields(standin.pid)
        assert got, "the stand-in did not start"
        sid, since = int(got[3]), int(got[4])
        assert sid == standin.pid, (sid, standin.pid)
        jid = "1797900000-k1-" + uuid.uuid4().hex[:8]
        row = _built_row(data, jid,
                         [{"sid": sid, "leader_starttime": since - 5}])
        bgjob._write_registry(str(data), {jid: row})
        bgjob.stop(jid, data_dir=str(data), grace=1.0)
        assert _lives(standin.pid), (
            "the stop signalled a process in a session id the kernel had "
            "reused: the recorded start time did not match the leader that "
            "holds the id now, and it was swept anyway")
    finally:
        _kill(standin.pid)
        try:
            standin.wait(timeout=10)
        except Exception:
            pass


def test_a_stop_does_not_say_stopped_over_a_tokenless_child_that_lives(
        tmp_path, monkeypatch):
    """The verdict, on any rung: something the job started is still running.

    THE KILL HALF OF #466 CANNOT BE SEEN ON A BUBBLEWRAP BOX, because the
    sandbox's own pid namespace takes the command's children with it when the
    sandbox dies - so the test above runs without the sandbox and says so.
    This asks the question that does not depend on a rung: a row whose
    recorded session holds a live child with no token on it, and a tracked
    process this stop really does signal. The stop may not answer "stopped"
    while that child is alive. It used to, because the child carries no token
    and nothing else was asked; it says "stopping", which is what a job that
    was told to stop and is not gone reads as.

    The group sweep is neutered here on purpose: this is about the answer, not
    about the kill, and the sweep would otherwise take the child and make the
    answer true.
    """
    data = tmp_path / "data"
    data.mkdir()
    jid = "1797900001-k1-" + uuid.uuid4().hex[:8]
    child = subprocess.Popen(["/bin/sh", "-c", "sleep 30"],
                             start_new_session=True)
    carrier = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)",
         bgjob.MARKER + jid], start_new_session=True)
    try:
        got = bgjob._stat_fields(child.pid)
        assert got, "the child did not start"
        row = _built_row(data, jid,
                         [{"sid": int(got[3]), "leader_starttime": int(got[4])}])
        row["pid"] = carrier.pid
        row["leader_starttime"] = int(bgjob._stat_fields(carrier.pid)[4])
        bgjob._write_registry(str(data), {jid: row})
        deadline = time.time() + 5
        while time.time() < deadline and carrier.pid not in bgjob._carriers(
                row["token"]):
            time.sleep(0.02)
        assert carrier.pid in bgjob._carriers(row["token"]), \
            "the tracked process does not carry the token"
        monkeypatch.setattr(bgjob, "_own_groups", lambda r: [])
        bgjob.stop(jid, data_dir=str(data), grace=1.0)
        st = bgjob.status(jid, data_dir=str(data))
        assert _lives(child.pid), "the child died; this " \
            "test needs it alive to ask what the stop says"
        assert st["status"] != "stopped", (
            "the stop said stopped while a child of the command, carrying no "
            "token, was still running: " + repr(st["status"]))
    finally:
        monkeypatch.undo()
        for p in (child, carrier):
            _kill(p.pid)
            try:
                p.wait(timeout=10)
            except Exception:
                pass


def _wait_marker(pid: int, marker: str, seconds: float = 15.0) -> bool:
    """Wait for a freshly started child to be the process we started.

    A Popen is not the command yet: between the fork and the exec,
    /proc/<pid>/cmdline still holds the parent's command line, so asking
    immediately is a race the loaded runner loses (measured on CI, run
    50552016163: both tests below failed with "the stand-in did not start").
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _alive_pid(pid, marker):
            return True
        time.sleep(0.02)
    return _alive_pid(pid, marker)


def _alive_pid(pid: int, marker: str) -> bool:
    """Is this exact pid still running, with this marker in its command line?

    Read from /proc directly: the scan above is a substring test, and the
    whole point of the next two tests is that a substring is not the same
    question as "is this the job".
    """
    try:
        with open("/proc/%d/cmdline" % int(pid), "rb") as f:
            return marker.encode() in f.read()
    except OSError:
        return False


def test_a_stop_does_not_signal_a_process_carrying_a_longer_token(tmp_path):
    """One job's token is a prefix of another's, so the match needs a boundary.

    new_id's last field is unpadded: `...-45` is a strict prefix of `...-4567`,
    and both are ids a registry can hold. A substring match then treats the
    second job's process as the first job's, and stopping the first signals
    the second's process group - a stop that kills somebody else's command.
    """
    jid, data, token, _pid = _start(tmp_path)
    other = subprocess.Popen(["/bin/sh", "-c", "sleep 30", token + "0"],
                             start_new_session=True)
    try:
        assert _wait_marker(other.pid, token + "0"), "the stand-in did not start"
        bgjob.stop(jid, data_dir=data, grace=1.0)
        assert _alive_pid(other.pid, token + "0"), (
            "a stop of one job killed a process carrying a longer token: the "
            "match is a substring, not a token")
    finally:
        _kill(other.pid)
        other.wait(timeout=10)
        for stray in _scan(token):
            _kill(stray)


def test_a_stop_sweeps_a_sandbox_whose_tracked_pid_is_already_gone(tmp_path):
    """The case the sweep exists for, and the one a `live` sweep misses.

    `live` is the jobs whose tracked pid was alive when the stop landed. When
    that pid has gone and the sandbox has not - #271's shape - sweeping `live`
    sweeps nothing, and the stop reports done over a command still running.
    """
    jid, data, token, pid = _start(tmp_path)
    os.kill(pid, signal.SIGKILL)
    deadline = time.time() + 10
    while time.time() < deadline and bgjob._alive(pid, token):
        time.sleep(0.05)
    assert not bgjob._alive(pid, token), "the tracked pid did not die"
    stray = subprocess.Popen(["/bin/sh", "-c", "sleep 30", token],
                             start_new_session=True)
    try:
        assert _wait_marker(stray.pid, token), "the stand-in did not start"
        bgjob.stop(jid, data_dir=data, grace=1.0)
        assert not _alive_pid(stray.pid, token), (
            "the stop swept nothing because the tracked pid was already dead, "
            "so the sandbox it was holding kept running")
    finally:
        _kill(stray.pid)
        stray.wait(timeout=10)
        for left in _scan(token):
            _kill(left)



def test_a_token_carrier_outside_the_jobs_sessions_is_not_the_job(
        tmp_path, monkeypatch):
    """The token is a hint; the kernel's session is the identity.

    Under #271's design a process that carries the job's token but is in a
    session of its own is not part of the job, so it does not keep the job
    from being verified gone. This is the test that pins the change of
    mechanism: the same stand-in that held a stop in "stopping" while the
    token was the proof no longer does.
    """
    jid, data, token, pid = _start(tmp_path)
    standin = subprocess.Popen(["/bin/sh", "-c", "sleep 30", token],
                               start_new_session=True)
    try:
        assert _wait_marker(standin.pid, token), "the stand-in did not start"
        os.kill(pid, signal.SIGKILL)
        deadline = time.time() + 10
        while time.time() < deadline and bgjob._alive(pid, token):
            time.sleep(0.05)
        monkeypatch.setattr(bgjob, "_signal", lambda *a, **k: None)
        bgjob.stop(jid, data_dir=data, grace=1.0)
        st = bgjob.status(jid, data_dir=data)
        # A CARRIER IN NO RECORDED SESSION IS "COULD NOT VERIFY" (12-20,
        # review of #326). It may be a process that setsid'd after we looked,
        # so the sessions cannot say the job is gone - and the token is not
        # proof either way. The stop says it could not verify rather than
        # claiming a stop, which is the honest answer for both.
        assert st["status"] == "stop_failed", (
            "a live token carrier in its own session let the stop claim the "
            "job was gone: " + repr(st["status"]))
        assert st.get("stop_failed_left"), st
    finally:
        monkeypatch.undo()
        _kill(standin.pid)
        standin.wait(timeout=10)
        # THE JOB'S OWN GROUP, NOT ONLY WHAT CARRIES THE TOKEN (20 Dec, #466).
        # The tracked pid is SIGKILLed above to reach the unverified state, so
        # _kill's os.getpgid(pid) cannot find the group any more and falls
        # back to a pid that is already gone. The command the job started
        # carries no token of its own - the token rides on the shell that
        # started it - so the scan below never saw it and it outlived the
        # test. The group id is the pid the job was started under, and a group
        # outlives its leader while any member is in it.
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
        for left in _scan(token):
            _kill(left)


def test_a_stop_kills_a_child_of_the_command_that_carries_no_token(
        tmp_path):
    """A child with no token on it, and the sweep that has to find it (#466).

    THE TOKEN IS NOT ON EVERYTHING A JOB STARTS. It rides in the command line
    of the shell that runs the command, so a process the command starts - a
    daemon, anything that calls setsid - carries none of it, and a scan for
    the token cannot see it. Nor does the registered pid's group reach it once
    it has a session of its own. Measured on the head this test was written
    against: the stop reported `stopped: True` and `sleep 30.<pid>` was alive
    afterwards, which is the one lie an emergency stop may not tell.

    WHY THIS RUNS WITHOUT THE SANDBOX. Inside bubblewrap the sandbox's own pid
    namespace takes the command's children with it when the sandbox dies, so
    the missing sweep cannot show there. The shape that shows it is the rung
    with no namespace - landlock, or the unconfined rung a box without
    bubblewrap falls to - which is what sandbox=False starts here. That is a
    real deploy shape, not a test-only one.

    The child is a `setsid sleep`, so it leaves the job's group and outlives
    the shell that started it, and its own command line carries only its
    duration.
    """
    tag = f"30.{os.getpid()}"
    jid, data, token, _pid = _start(
        tmp_path, f"sh -c 'setsid sleep {tag} & wait'", sandbox=False)
    try:
        deadline = time.time() + 15
        while time.time() < deadline and not _scan(tag):
            time.sleep(0.05)
        assert _scan(tag), "the child never started"
        bgjob.stop(jid, data_dir=data, grace=1.0)
        left = _scan(tag)
        assert left == [], (
            "the stop left a child of the command behind, and it carries no "
            "token so the token sweep cannot see it: " + repr(left))
    finally:
        for stray in _scan(tag):
            _kill(stray)
        for stray in _scan(token):
            _kill(stray)


def test_without_the_group_sweep_that_child_outlives_the_stop(
        tmp_path, monkeypatch):
    """The canfail: neuter the group sweep and the same child keeps running.

    The token sweep is left working, so what is measured is the sweep this
    change adds rather than the stop as a whole.
    """
    tag = f"30.{os.getpid()}"
    jid, data, token, _pid = _start(
        tmp_path, f"sh -c 'setsid sleep {tag} & wait'", sandbox=False)
    monkeypatch.setattr(bgjob, "_own_groups", lambda row: [])
    try:
        deadline = time.time() + 15
        while time.time() < deadline and not _scan(tag):
            time.sleep(0.05)
        assert _scan(tag), "the child never started"
        bgjob.stop(jid, data_dir=data, grace=1.0)
        assert _scan(tag), (
            "the child died with the group sweep neutered, so the test above "
            "is not measuring the sweep")
    finally:
        monkeypatch.undo()
        for stray in _scan(tag):
            _kill(stray)
        for stray in _scan(token):
            _kill(stray)
