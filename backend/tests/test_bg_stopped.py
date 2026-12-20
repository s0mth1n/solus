"""A job he stopped reports stopped, not finished.

status() read the child's exit file, and a stopped job writes an exit code on
its way out, so the exit file won: the app said "Finished. Exit -15." about a
command he had just stopped. The registry and the exit file are two records of
the same job; the precedence between them belongs in one place.
"""
import os
import time

from solus import bgjob


def _ws(store: str) -> str:
    """A working folder BELOW the store, never the store itself.

    A job whose cwd is the data dir is refused on purpose (12-17): that bind
    would put the store and the secrets file inside the sandbox. These tests
    predate the refusal and used the store as the workspace by accident -
    which also let the child write its exit file by accident, hiding the bug
    that the exit file's own folder was not in the sandbox at all (main
    12-18)."""
    p = os.path.join(store, "ws")
    os.makedirs(p, exist_ok=True)
    return p


def _wait_status(jid, data_dir, want, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == want:
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


def test_a_stopped_job_reports_stopped(tmp_path):
    rec = bgjob.start("sleep 30", data_dir=str(tmp_path), cwd=_ws(str(tmp_path)))
    jid = rec["id"]
    _wait_status(jid, str(tmp_path), "running")
    bgjob.stop(jid, data_dir=str(tmp_path))

    # WAIT FOR THE STATE THE TEST ASSERTS (12-20, #272). A stop whose sandbox
    # is still carrying the token reads "stopping" for a moment - neither
    # stopped nor lost - so asking the instant after the call is the shape
    # #253 fixed in the other stop tests.
    st = _wait_status(jid, str(tmp_path), "stopped")
    assert st["status"] == "stopped", st
    note = bgjob.render(st)
    assert "Stopped." in note, note
    assert "Finished." not in note, note


def test_a_job_that_really_finished_still_says_finished(tmp_path):
    rec = bgjob.start("echo done", data_dir=str(tmp_path), cwd=_ws(str(tmp_path)))
    jid = rec["id"]
    st = _wait_status(jid, str(tmp_path), "finished")
    assert st["status"] == "finished", st
    assert "Finished." in bgjob.render(st)
    assert "Stopped." not in bgjob.render(st)


def test_a_stopped_job_stays_stopped_even_if_it_leaves_an_exit_code(
        tmp_path):
    """The sentence comes from the guard, not from an absent exit code.

    Today the stop path writes no exit code, so "Stopped." wins by default
    and nothing proves the precedence in status()/render() holds. A killed
    child that reports 143 is the obvious future change, and it would put a
    signal's sentence next to a job the owner stopped. Writing the exit file
    here is that change, without the change.
    """
    d = str(tmp_path)
    rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))
    jid = rec["id"]
    _wait_status(jid, d, "running")
    bgjob.stop(jid, data_dir=d)
    # A STOP IS A SIGNAL, NOT AN EVENT (12-19, #228). stop() sends it and the
    # child dies asynchronously, so the next line can run while the process is
    # still alive: under the full suite's load that is how this test failed on
    # CI while passing alone. Wait for the state this test asserts, with a
    # bound, so a stop that never lands fails here with a sentence rather than
    # hanging the run.
    st = _wait_status(jid, d, "stopped", seconds=10.0)
    assert st.get("status") == "stopped", (
        "the stop was sent and the job still reads %r after 10s: %r"
        % (st.get("status"), st))
    with open(rec["exit_file"], "w", encoding="utf-8") as f:
        f.write("143")           # the shell's status for SIGTERM

    st = bgjob.status(jid, data_dir=d)
    assert st["exit_code"] == 143, st
    assert st["status"] == "stopped", st
    note = bgjob.render(st)
    assert "Stopped." in note, note
    assert "Finished." not in note, note
    assert "SIGTERM" not in note, note


def test_a_stop_that_lands_while_the_pid_is_unreadable_still_stops_the_row(
        tmp_path):
    """The stop's own record of what it signalled, not one sample of liveness.

    THE CI RED (12-20, #305). The tracked pid is bwrap and the launcher execs
    into it, so for an instant /proc/<pid>/cmdline is empty. A stop that
    samples inside that window sees nothing alive, so the group signal never
    goes out - and the token sweep, taken a moment later, finds the sandbox and
    kills it anyway. The job was stopped; `was_alive` says this stop did
    nothing; the row is left saying "running"; and status() reads the job it
    just killed as 'gone'/'lost'. That is `assert 'gone' == 'stopped'` on CI,
    which is the one sentence a stop may not get wrong.

    The window is reproduced here by making the first liveness sample of the
    tracked pid miss, which is exactly what the exec window does.
    """
    d = str(tmp_path)
    rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))
    jid = rec["id"]
    _wait_status(jid, d, "running")
    real = bgjob._alive
    missed = {"done": False}

    def _alive_with_one_miss(pid, token):
        if pid == int(rec["pid"]) and not missed["done"]:
            missed["done"] = True
            return False              # the exec window: cmdline is empty
        return real(pid, token)

    bgjob._alive = _alive_with_one_miss
    try:
        bgjob.stop(jid, data_dir=d)
    finally:
        bgjob._alive = real
    assert missed["done"], "the first sample did not miss: the test proved nothing"

    st = _wait_status(jid, d, "stopped", seconds=10.0)
    assert st["status"] == "stopped", (
        "a job this stop killed reads %r: %r" % (st.get("status"), st))
    note = bgjob.render(st)
    assert "Stopped." in note, note
    # and the command really is gone: the row is not claiming a stop that did
    # not happen
    end = time.time() + 5
    while time.time() < end and bgjob._carriers(rec["token"]):
        time.sleep(0.05)
    assert bgjob._carriers(rec["token"]) == []
