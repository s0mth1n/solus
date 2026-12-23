"""Row 71: a process manager, not a memory of ids.

A background job already had start, status and stop, a registry on disk
that a stop reaches across processes, and a reconcile at boot that marks a
job the box outlived. What it did not have was the manager's own question:
what is running right now, each with its own state, after a restart too.
And a job that died said "Exit 137." with no reason.

The state is never worked out twice: overview() asks status(), which is the
one place the precedence between the registry and the exit file lives.
"""
import os
import signal
import time

from stick import bgjob, tools
from test_core import make_app, run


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


def _wait(jid, data_dir, want, seconds=6.0):
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == want:
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


def test_the_list_names_what_is_running_with_its_own_state(tmp_path):
    d = str(tmp_path)
    live = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))
    done = bgjob.start("echo done", data_dir=d, cwd=_ws(d))
    try:
        _wait(live["id"], d, "running")
        _wait(done["id"], d, "finished")
        rows = bgjob.overview(d)
        # newest first, and every row carries the state status() computes
        assert [r["id"] for r in rows] == [done["id"], live["id"]], rows
        by_id = {r["id"]: r for r in rows}
        assert by_id[live["id"]]["status"] == "running"
        assert by_id[done["id"]]["status"] == "finished"
        note = bgjob.render_list(rows)
        assert note.splitlines()[0] == "1 running.", note
        assert f"#{live['id']} running" in note and "sleep 30" in note, note
        assert f"#{done['id']} exit 0" in note, note
    finally:
        bgjob.stop(live["id"], data_dir=d)


def test_stopping_one_leaves_the_other_running(tmp_path):
    d = str(tmp_path)
    one = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))
    two = bgjob.start("sleep 40", data_dir=d, cwd=_ws(d))
    try:
        _wait(one["id"], d, "running")
        _wait(two["id"], d, "running")
        bgjob.stop(one["id"], data_dir=d)
        by_id = {r["id"]: r for r in bgjob.overview(d)}
        # the listing must not work the state out again: a stopped job that
        # reads as finished here is the defect the status precedence fixed
        assert by_id[one["id"]]["status"] == "stopped", by_id[one["id"]]
        assert by_id[two["id"]]["status"] == "running", by_id[two["id"]]
        note = bgjob.render_list(list(by_id.values()))
        assert "1 running." in note, note
        assert "stopped by him" in note, note
    finally:
        bgjob.stop(two["id"], data_dir=d)


def test_a_job_killed_by_a_signal_says_why(tmp_path):
    d = str(tmp_path)
    rec = bgjob.start("sh -c 'kill -9 $$'", data_dir=d, cwd=_ws(d))
    st = _wait(rec["id"], d, "finished")
    assert st["exit_code"] == 137, st
    note = bgjob.render(st)
    assert "Exit 137." in note, note
    assert "SIGKILL" in note, note
    assert "usually memory" in note, note


def test_a_plain_exit_code_gets_no_invented_reason():
    assert bgjob.why_died(1) == "" and bgjob.why_died(0) == ""
    note = bgjob.render({"found": True, "status": "finished",
                         "exit_code": 1, "tail": []})
    assert "Exit 1." in note and "SIG" not in note, note
    # a signal read straight from a wait is negative, and is the same event
    assert "SIGTERM" in bgjob.why_died(-15)
    assert "not found" in bgjob.why_died(127)


def test_the_list_survives_a_restart_and_does_not_claim_a_dead_job(tmp_path):
    d = str(tmp_path)
    rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))
    _wait(rec["id"], d, "running")
    pid = bgjob.status(rec["id"], data_dir=d)["pid"]
    # the box went away under it: the process is gone and no exit file was
    # written, which is exactly what the registry cannot see by itself
    os.killpg(pid, signal.SIGKILL)
    time.sleep(0.2)
    assert bgjob.reconcile(d) == [rec["id"]]
    rows = bgjob.overview(d)
    # reconcile marks the row "lost"; status() reports the same fact as
    # "gone" because there is no exit status to read, and both render alike
    assert rows and rows[0]["status"] in ("lost", "gone"), rows
    note = bgjob.render_list(rows)
    assert note.splitlines()[0] == "Nothing is running.", note
    assert "gone without an exit status" in note, note


def test_the_tool_answers_what_is_running(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    d = str(app.cfg.data_dir)
    # THE COUNT IS THE ASSERTION, SO THE REGISTRY STARTS EMPTY (main 12-18):
    # earlier tests in this file leave their own sleepers in the same data
    # dir, and before the exit-file bind was fixed those jobs never actually
    # started, so "1 running." was true by accident.
    for _row in bgjob.overview(d):
        bgjob.stop(_row["id"], data_dir=d)
    rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))
    try:
        _wait(rec["id"], d, "running")
        ctx = tools.ToolContext(app.cfg, app.store)
        out = run(tools.run_tool("list_commands", {}, ctx, app))
        assert "1 running." in out, out
        assert rec["id"] in out and "sleep 30" in out, out
    finally:
        srv.stop()
        bgjob.stop(rec["id"], data_dir=d)
