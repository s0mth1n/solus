"""A stop that could not verify says so, and every reader says it (12-20, #271).

Slice 2 of the design on #271, and the second half of its amendment: an
incomplete record must not read as a complete one, and a stop that cannot
verify the sandbox is gone resolves to `stop_failed` - a terminal state that
names what is still running - rather than to `stopped` or to a resting
`stopping`.

The rows here are built rather than raced: a job whose sessions were never
settled is a fact about a row. Each one is given a live carrier, because the
reason a stop cannot verify is that something may still be running - with
nothing alive and no carrier the job is simply gone, and stopping it is not
this stop's to report.
"""
import os
import signal
import subprocess
import sys
import time
import uuid

from stick import bgjob, procs


def _unsettled_row(tmp_path):
    data = str(tmp_path)
    # A STOP KILLS BY TOKEN, SO NO TWO JOBS MAY SHARE ONE (12-20). With a fixed
    # id here, a stop in one test killed the carrier another test was holding,
    # and that test then read "gone" for a job it had every reason to call
    # unverified. Under -n 4 that was two reds in this file and none when it
    # ran alone.
    jid = "1797729100-k1-" + uuid.uuid4().hex[:8]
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
        "sessions": [],
        "sessions_complete": False,
        "mechanism": "session",
    }
    bgjob._write_registry(data, {jid: row})
    # The carrier must be findable the way the stop finds one: the token in a
    # live /proc/<pid>/cmdline. A shell that execs its single command drops the
    # token, so this one stays a python process with the token in its argv, and
    # the wait below is on the scan itself rather than on a fixed sleep.
    carrier = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", row["token"]],
        start_new_session=True)
    deadline = time.time() + 5
    while time.time() < deadline and carrier.pid not in bgjob._carriers(row["token"]):
        time.sleep(0.02)
    assert carrier.pid in bgjob._carriers(row["token"]), "the carrier is not carrying the token"
    return jid, data, row, carrier


def _cleanup(carrier):
    try:
        os.killpg(os.getpgid(carrier.pid), signal.SIGKILL)
    except OSError:
        try:
            carrier.kill()
        except OSError:
            pass
    try:
        carrier.wait(timeout=10)
    except Exception:
        pass


def test_a_row_that_could_not_be_settled_cannot_verify_gone(tmp_path):
    _jid, _data, row, carrier = _unsettled_row(tmp_path)
    try:
        assert bgjob._verify_gone(row) == "could not verify"
    finally:
        _cleanup(carrier)


def test_the_stop_resolves_to_stop_failed_not_stopped(tmp_path):
    jid, data, _row, carrier = _unsettled_row(tmp_path)
    try:
        bgjob.stop(jid, data_dir=data, grace=0.2)
        st = bgjob.status(jid, data_dir=data)
        assert st["status"] == "stop_failed", st
        assert st["reason"] == "failed", st
        assert st.get("stop_failed_why"), st
    finally:
        _cleanup(carrier)


def test_the_one_job_sentence_says_i_could_not_stop_it(tmp_path):
    jid, data, _row, carrier = _unsettled_row(tmp_path)
    try:
        bgjob.stop(jid, data_dir=data, grace=0.2)
        said = bgjob.render(bgjob.status(jid, data_dir=data))
        assert "couldn't stop it" in said, said
        assert "Stopped." not in said, said
    finally:
        _cleanup(carrier)


def test_the_listing_says_it_too(tmp_path):
    jid, data, _row, carrier = _unsettled_row(tmp_path)
    try:
        bgjob.stop(jid, data_dir=data, grace=0.2)
        said = bgjob.render_list(bgjob.overview(data))
        assert "could not be stopped" in said, said
        assert "gone without an exit status" not in said, said
    finally:
        _cleanup(carrier)


def test_the_other_listing_says_it_too(tmp_path):
    jid, data, _row, carrier = _unsettled_row(tmp_path)
    try:
        bgjob.stop(jid, data_dir=data, grace=0.2)
        said = procs.summary(data)
        assert "could not be stopped" in said, said
        assert "gone without an exit status" not in said, said
    finally:
        _cleanup(carrier)


def test_the_notice_says_it_and_is_not_a_death(tmp_path):
    jid, data, _row, carrier = _unsettled_row(tmp_path)
    try:
        bgjob.stop(jid, data_dir=data, grace=0.2)
        said = procs.notice(bgjob.status(jid, data_dir=data))
        assert "could not be stopped" in said, said
        assert "died" not in said, said
    finally:
        _cleanup(carrier)


def test_a_stop_that_claims_it_signalled_did_signall(tmp_path, monkeypatch):
    """The sentence and the behaviour are one thing (12-20, review of #326)."""
    jid, data, _row, carrier = _unsettled_row(tmp_path)
    calls = []
    real = bgjob._signal
    monkeypatch.setattr(bgjob, "_signal",
                        lambda pid, sig: (calls.append((int(pid), int(sig))),
                                          True)[1])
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
        _cleanup(carrier)


def test_a_live_carrier_outside_the_sessions_makes_the_verdict_uncertain(
        tmp_path):
    """A process that setsid'd after we looked is in no recorded session."""
    _jid, _data, row, carrier = _unsettled_row(tmp_path)
    try:
        row["sessions_complete"] = True
        row["sessions"] = []
        assert bgjob._verify_gone(row) == "could not verify", (
            "a live carrier in no recorded session was called gone")
    finally:
        _cleanup(carrier)


def test_sessions_complete_is_a_boolean_from_the_code_that_writes_it(tmp_path):
    """Through start(), because a flag written by hand proves nothing."""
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

    The process handed in HAS A CHILD on purpose: a tree of one takes the
    early return, which hands back a literal True and would hide a flag that
    had been rebound to a process start time.
    """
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
        _cleanup(parent)


def test_the_cgroup_probe_makes_the_directory_it_would_make():
    """The probe does what it probes for, so it cannot disagree with the use."""
    ok, why = bgjob._cgroup_probe()
    assert isinstance(ok, bool)
    assert isinstance(why, str)
    if not ok:
        assert why, "a refusal with no reason cannot be acted on"
