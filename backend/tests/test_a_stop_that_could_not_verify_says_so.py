"""A stop that could not verify says so, and every reader says it (12-20, #271).

Slice 2 of the design on #271, and the second half of its amendment: an
incomplete record must not read as a complete one, and a stop that cannot
verify the sandbox is gone resolves to `stop_failed` - a terminal state that
names what is still running - rather than to `stopped` or to a resting
`stopping`.

The rows here are written directly: a job whose sessions were never settled is
a fact about a row, not something to race for.
"""
import os
import time

from solus import bgjob, procs


def _unsettled_row(tmp_path):
    """A job whose tracked pid is dead and whose sessions were never settled."""
    data = str(tmp_path)
    jid = "1797729100-k1-5151"
    row = {
        "id": jid,
        "command": "sleep 30",
        "cwd": data,
        "log": os.path.join(data, "bg", jid + ".log"),
        "exit_file": os.path.join(data, "bg", jid + ".exit"),
        "task": None,
        "started": time.time() - 3,
        "status": "running",
        "token": bgjob.MARKER + jid,
        "sandboxed": True,
        "confinement": "bwrap",
        "sandbox_reason": "",
        "pid": 999999,
        "leader_starttime": 1,
        # the honest half: we never saw the command's session
        "sessions": [],
        "sessions_complete": False,
        "mechanism": "session",
    }
    bgjob._write_registry(data, {jid: row})
    return jid, data, row


def test_a_row_that_could_not_be_settled_cannot_verify_gone(tmp_path):
    _jid, _data, row = _unsettled_row(tmp_path)
    assert bgjob._verify_gone(row) == "could not verify"


def test_the_stop_resolves_to_stop_failed_not_stopped(tmp_path):
    jid, data, _row = _unsettled_row(tmp_path)
    bgjob.stop(jid, data_dir=data, grace=0.2)
    st = bgjob.status(jid, data_dir=data)
    assert st["status"] == "stop_failed", st
    assert st["reason"] == "failed", st
    assert st.get("stop_failed_why"), st


def test_the_one_job_sentence_says_i_could_not_stop_it(tmp_path):
    jid, data, _row = _unsettled_row(tmp_path)
    bgjob.stop(jid, data_dir=data, grace=0.2)
    said = bgjob.render(bgjob.status(jid, data_dir=data))
    assert "couldn't stop it" in said, said
    assert "Stopped." not in said, said


def test_the_listing_says_it_too(tmp_path):
    jid, data, _row = _unsettled_row(tmp_path)
    bgjob.stop(jid, data_dir=data, grace=0.2)
    said = bgjob.render_list(bgjob.overview(data))
    assert "could not be stopped" in said, said
    assert "gone without an exit status" not in said, said


def test_the_other_listing_says_it_too(tmp_path):
    jid, data, _row = _unsettled_row(tmp_path)
    bgjob.stop(jid, data_dir=data, grace=0.2)
    said = procs.summary(data)
    assert "could not be stopped" in said, said
    assert "gone without an exit status" not in said, said


def test_the_notice_says_it_and_is_not_a_death(tmp_path):
    jid, data, _row = _unsettled_row(tmp_path)
    bgjob.stop(jid, data_dir=data, grace=0.2)
    said = procs.notice(bgjob.status(jid, data_dir=data))
    assert "could not be stopped" in said, said
    assert "died" not in said, said


def test_the_cgroup_probe_makes_the_directory_it_would_make(tmp_path):
    """The probe does what it probes for, so it cannot disagree with the use."""
    ok, why = bgjob._cgroup_probe()
    assert isinstance(ok, bool)
    assert isinstance(why, str)
    # on this box the mkdir is refused, and the reason is the mkdir's own
    if not ok:
        assert why, "a refusal with no reason cannot be acted on"
        assert "Permission" in why or "no cgroup" in why or "OSError" in why, why


def test_sessions_complete_is_a_boolean_from_the_code_that_writes_it(tmp_path):
    """Through start(), because a flag written by hand proves nothing.

    This is the test that was missing when `_sessions_of` returned a process
    start time where a boolean belongs: every row then read as complete, the
    start-mark check never ran, and a stop could say `stopped` about a sandbox
    nobody verified. A hand-written row cannot catch that; this can.
    """
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    rec = bgjob.start("sleep 30", data_dir=str(data), cwd=str(work))
    jid = rec["id"]
    try:
        deadline = time.time() + 15
        st = {}
        while time.time() < deadline:
            st = bgjob.status(jid, data_dir=str(data))
            if st.get("status") == "running" and st.get("pid"):
                break
            time.sleep(0.05)
        flag = st.get("sessions_complete")
        assert flag is True, (
            "sessions_complete is not a boolean from start(): " + repr(flag))
        assert st.get("sessions"), st
    finally:
        bgjob.stop(jid, data_dir=str(data), grace=1.0)


def test_no_start_mark_means_not_complete():
    """The flag comes from the measurement: no mark, no completeness.

    The process handed in HAS A CHILD on purpose. A tree with one process
    takes the early return, which hands back a literal True and would hide a
    flag that had been rebound to a process start time - the bug this pins.
    With a child, the settle loop walks the tree, and a rebound flag comes
    back as that start time instead of a boolean.
    """
    import subprocess
    # ITS OWN GROUP, so the cleanup cannot signal the test runner's group -
    # which is exactly what it did the first time this test was written, and
    # it took the pytest process down with it.
    parent = subprocess.Popen(["/bin/sh", "-c", "sleep 30 & wait"],
                              start_new_session=True)
    try:
        time.sleep(0.2)
        sessions, complete = bgjob._sessions_of(
            parent.pid, "/nonexistent/solus-no-log", 0.2)
        assert complete is False, (
            "a settle window with no start mark reported complete: "
            + repr(complete))
        assert isinstance(sessions, list)
    finally:
        import os as _os
        import signal as _signal
        try:
            _os.killpg(_os.getpgid(parent.pid), _signal.SIGKILL)
        except OSError:
            parent.kill()
        parent.wait(timeout=10)


def test_a_live_carrier_outside_the_sessions_makes_the_verdict_uncertain(
        tmp_path):
    """A process that setsid'd after we looked is in no recorded session."""
    _jid, _data, row = _unsettled_row(tmp_path)
    row["sessions_complete"] = True
    row["sessions"] = []
    import subprocess
    stray = subprocess.Popen(["/bin/sh", "-c", "sleep 30",
                              row["token"]], start_new_session=True)
    try:
        time.sleep(0.2)
        assert bgjob._verify_gone(row) == "could not verify", (
            "a live carrier in no recorded session was called gone")
    finally:
        # THE GROUP, NOT THE SHELL: the shell is the leader, the sleep is its
        # child, and killing only the shell leaves the sleep behind.
        import os as _os
        import signal as _signal
        try:
            _os.killpg(_os.getpgid(stray.pid), _signal.SIGKILL)
        except OSError:
            stray.kill()
        stray.wait(timeout=10)


def test_a_stop_that_claims_it_signalled_did_signall(tmp_path, monkeypatch):
    """The sentence and the behaviour are one thing (12-20, review of #326).

    A row used to say "signalled it, and could not verify" for every
    unverified job - including one whose pid was already dead and which had
    nothing left to signal. The sentence is pinned to the calls here: if it
    says signalled, a signal happened; if it says nothing was left to signal,
    none did.
    """
    jid, data, _row = _unsettled_row(tmp_path)
    calls = []
    real = bgjob._signal
    monkeypatch.setattr(bgjob, "_signal",
                        lambda pid, sig: calls.append((int(pid), int(sig))))
    try:
        bgjob.stop(jid, data_dir=data, grace=0.2)
        st = bgjob.status(jid, data_dir=data)
        why = str(st.get("stop_failed_why") or "")
        assert st["status"] == "stop_failed", st
        if calls:
            assert "signalled it" in why, (why, calls)
        else:
            assert "nothing was left to signal" in why, (why, calls)
            assert "signalled it" not in why, (why, calls)
    finally:
        monkeypatch.setattr(bgjob, "_signal", real)


def test_a_live_job_is_signalled_and_the_row_says_so(tmp_path, monkeypatch):
    """The other side of the same sentence: a live pid is a signal."""
    import subprocess
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    rec = bgjob.start("sleep 30", data_dir=str(data), cwd=str(work))
    jid = rec["id"]
    calls = []
    real = bgjob._signal
    monkeypatch.setattr(bgjob, "_signal",
                        lambda pid, sig: calls.append((int(pid), int(sig))))
    try:
        deadline = time.time() + 15
        st = {}
        while time.time() < deadline:
            st = bgjob.status(jid, data_dir=str(data))
            if st.get("status") == "running" and st.get("pid"):
                break
            time.sleep(0.05)
        bgjob.stop(jid, data_dir=str(data), grace=0.3)
        assert calls, "a live job was stopped with no signal sent"
        after = bgjob.status(jid, data_dir=str(data))
        why = str(after.get("stop_failed_why") or "")
        if after["status"] == "stop_failed":
            assert "signalled it" in why, (why, calls)
    finally:
        monkeypatch.setattr(bgjob, "_signal", real)
        # the real stop, now that the patch is off, so nothing is left behind
        bgjob.stop(jid, data_dir=str(data), grace=1.0)
