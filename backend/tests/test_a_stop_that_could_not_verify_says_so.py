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
