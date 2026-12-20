"""A job being stopped reads as stopping in every place he reads it (12-20).

The third state was added to `status()` and that was not enough: `/ps` and the
death notice each branch on the state separately, so the same job read three
different ways depending on which command he typed. The rule this file pins:
when a state is added, every reader of the state is part of the change.

Each test here is one reader, and each one reds if that reader's own branch is
removed - not one test for the state with three assertions in it.

The row is written directly rather than produced by a race: a tracked pid that
is dead with its sandbox still carrying the token is the state, and making one
by hand keeps these tests about the readers.
"""
import json
import os
import time

from solus import bgjob, procs


def _stopping_row(tmp_path):
    """A job stopped by him whose sandbox has not gone yet."""
    data = str(tmp_path)
    jid = "1797729000-k1-4242"
    row = {
        "id": jid,
        "command": "sleep 30",
        "cwd": data,
        "log": os.path.join(data, "bg", jid + ".log"),
        "exit_file": os.path.join(data, "bg", jid + ".exit"),
        "task": None,
        "started": time.time() - 3,
        "status": "stopping",
        "token": bgjob.MARKER + jid,
        "sandboxed": True,
        "confinement": "bwrap",
        "sandbox_reason": "",
        # a pid that is not there: the tracked process is gone
        "pid": 999999,
    }
    bgjob._write_registry(data, {jid: row})
    return jid, data, row


def test_status_says_stopping_not_gone(tmp_path):
    jid, data, _row = _stopping_row(tmp_path)
    st = bgjob.status(jid, data_dir=data)
    assert st["status"] == "stopping", st
    assert st["reason"] == "killing", st


def test_render_says_stopping_and_not_stopped(tmp_path):
    """The one-job sentence: it may not say stopped, and may not say ended."""
    jid, data, _row = _stopping_row(tmp_path)
    said = bgjob.render(bgjob.status(jid, data_dir=data))
    assert "Stopping" in said, said
    assert "Stopped." not in said, said
    assert "not running any more" not in said, said


def test_the_listing_says_it_is_still_shutting_down(tmp_path):
    """/ps: the box is not empty and the job has not gone without a status."""
    jid, data, _row = _stopping_row(tmp_path)
    said = bgjob.render_list(bgjob.overview(data))
    # the head line may not report an empty box ...
    assert said.splitlines()[0] != "Nothing is running.", said
    # ... and the job's own line says what is happening to it, rather than
    # falling through to a sentence about a job with no exit status.
    assert "stopped, and its sandbox is still shutting down" in said, said
    assert "gone without an exit status" not in said, said
    assert "not finished: no exit status" not in said, said


def test_the_watcher_does_not_announce_a_job_that_is_being_stopped(tmp_path):
    """observe() marks a job ended and returns it to be announced.

    A stopping job has not ended: marking it would write "lost" - a job he
    stopped reported as a lost one - and announce the same death back at him.
    """
    jid, data, _row = _stopping_row(tmp_path)
    assert procs.observe(data) == [], "a job being stopped was announced"
    rows = bgjob._read_registry(data)
    assert not rows[jid].get("ended"), rows[jid]
    assert rows[jid]["status"] == "stopping", rows[jid]


def test_the_notice_does_not_call_it_dead(tmp_path):
    """A caller that hands notice() a stopping row still gets the truth."""
    jid, data, _row = _stopping_row(tmp_path)
    said = procs.notice(bgjob.status(jid, data_dir=data))
    assert "has not ended yet" in said, said
    assert "not running any more" not in said, said
    assert "died" not in said, said


def test_the_other_listing_says_it_too(tmp_path):
    """procs.summary() is the second /ps path, and it had the same hole."""
    jid, data, _row = _stopping_row(tmp_path)
    said = procs.summary(data)
    assert said.splitlines()[0] != "Nothing is running.", said
    assert "stopped, and its sandbox is still shutting down" in said, said
    assert "gone without an exit status" not in said, said
