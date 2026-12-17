"""A background job's exit status reaches the app from inside the sandbox.

bgjob wraps the command so the CHILD writes its own exit code
("printf '%s' $? > <data>/bg/<id>.exit"), because after a restart the app is
no longer its parent and cannot reap. The child's sandbox gets one writable
bind - the workspace - and the log folder was not among them, so the printf
failed with "Directory nonexistent", no exit file was written, and status()
read a missing file as gone/lost for every job that ended. The log file in
that folder looked fine only because the parent captures stdout into it.

In a real deployment the data dir sits under the app and the workspace is
/workspace, so the two never overlap and every job read gone the moment it
ended (main 12-18).
"""
import time

from solus import bgjob


def _wait(jid, data_dir, want, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == want:
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


def test_a_job_below_the_store_ends_finished_with_its_exit_code(tmp_path):
    """The probe: a workspace below the store, so the exit folder is not
    inside any writable bind unless the job asks for it."""
    store = tmp_path / "store"
    ws = store / "workspace"
    ws.mkdir(parents=True)
    rec = bgjob.start("echo hi", data_dir=str(store), cwd=str(ws))
    assert "id" in rec, rec
    st = _wait(rec["id"], str(store), "finished")
    assert st["status"] == "finished", st
    assert st["exit_code"] == 0, st
    assert st.get("reason") != "lost", st


def test_a_failing_command_reports_its_own_exit_code(tmp_path):
    """A command that fails without calling exit itself: the wrapper's own
    printf still runs, which is what the design relies on."""
    store = tmp_path / "store"
    ws = store / "workspace"
    ws.mkdir(parents=True)
    rec = bgjob.start("false", data_dir=str(store), cwd=str(ws))
    assert "id" in rec, rec
    st = _wait(rec["id"], str(store), "finished")
    assert st["status"] == "finished", st
    assert st["exit_code"] == 1, st


def test_an_extra_writable_bind_that_covers_the_store_is_refused(tmp_path):
    """The same guard the workspace and the working folder get: one more rw
    bind must not be a way to hand bwrap the data dir itself."""
    import pytest
    from solus import landlock, shellrun
    if not shellrun.bwrap_available():
        pytest.skip("no proven sandbox on this box")
    store = tmp_path / "store"
    ws = store / "workspace"
    ws.mkdir(parents=True)
    with pytest.raises(landlock.UnsafeWorkspace):
        shellrun.bwrap_argv("true", str(ws), "/bin/sh", False,
                            data_dir=str(store), extra_rw=[str(store)])


def test_an_extra_writable_bind_inside_the_store_is_allowed(tmp_path):
    """The folder the exit file lives in is inside the store and is not a
    cover of it, so the job's own write path is allowed."""
    import pytest
    from solus import shellrun
    if not shellrun.bwrap_available():
        pytest.skip("no proven sandbox on this box")
    store = tmp_path / "store"
    ws = store / "workspace"
    logs = store / "bg"
    ws.mkdir(parents=True)
    logs.mkdir(parents=True)
    argv = shellrun.bwrap_argv("true", str(ws), "/bin/sh", False,
                               data_dir=str(store), extra_rw=[str(logs)])
    assert str(logs) in argv, argv
