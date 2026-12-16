"""A job he stopped reports stopped, not finished.

status() read the child's exit file, and a stopped job writes an exit code on
its way out, so the exit file won: the app said "Finished. Exit -15." about a
command he had just stopped. The registry and the exit file are two records of
the same job; the precedence between them belongs in one place.
"""
import time

from solus import bgjob


def _wait_status(jid, data_dir, want, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == want:
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


def test_a_stopped_job_reports_stopped(tmp_path):
    rec = bgjob.start("sleep 30", data_dir=str(tmp_path), cwd=str(tmp_path))
    jid = rec["id"]
    _wait_status(jid, str(tmp_path), "running")
    bgjob.stop(jid, data_dir=str(tmp_path))

    st = bgjob.status(jid, data_dir=str(tmp_path))
    assert st["status"] == "stopped", st
    note = bgjob.render(st)
    assert "Stopped." in note, note
    assert "Finished." not in note, note


def test_a_job_that_really_finished_still_says_finished(tmp_path):
    rec = bgjob.start("echo done", data_dir=str(tmp_path), cwd=str(tmp_path))
    jid = rec["id"]
    st = _wait_status(jid, str(tmp_path), "finished")
    assert st["status"] == "finished", st
    assert "Finished." in bgjob.render(st)
    assert "Stopped." not in bgjob.render(st)
