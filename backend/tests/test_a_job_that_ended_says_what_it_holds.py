"""A job that ended says what the record holds, not what the run probably
did (issue #313).

The phone asked for a listing inside its workspace, the job ran, and the
answer that reached the owner was:

    #1797787766-k11609-45308 is not running any more and left no exit status
    (the command may have ended its shell before the status was written, or
    the box may have restarted).
    It ran: ls -la
    Ran for 2s.

No listing, no exit code, and a paragraph of possibilities instead. Three
separate defects sat behind that shape, and these pin each of them:

- the record markers (`SOLUS-START:`, `SOLUS-EXIT:`) were shown as if they
  were the command's own output;
- nothing said that what is shown is the end of a longer log, or that the
  log hit the size cap - a truncation with no line about it;
- a job with no exit status closed its task as `done`, so a lost answer read
  as a success.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app  # noqa: E402

from solus import bgjob, procs  # noqa: E402


def _run(tmp_path, command: str, wait: float = 20.0) -> dict:
    """Start a job with no sandbox and wait for it to end; return its status."""
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "alpha.txt").write_text("x")
    row = bgjob.start(command, data_dir=str(tmp_path), cwd=str(ws),
                      sandbox=False)
    assert not row.get("refused"), row
    jid = row["id"]
    deadline = time.time() + wait
    while time.time() < deadline:
        st = bgjob.status(jid, data_dir=str(tmp_path))
        if st.get("status") != "running":
            return st
        time.sleep(0.2)
    raise AssertionError("the job never ended: "
                         + str(bgjob.status(jid, data_dir=str(tmp_path))))


def test_a_finished_job_shows_its_output_and_its_status(tmp_path):
    """The answer carries the listing and the exit code - the thing #313 is
    about. Before the change the listing was there but the code was not, and
    the record markers rode along as if they were output."""
    st = _run(tmp_path, "ls -la")
    assert st["status"] == "finished", st
    line = procs.notice(st)
    assert "alpha.txt" in line, line
    assert "Exit 0." in line, line
    assert "SOLUS-EXIT" not in line, line
    assert "SOLUS-START" not in line, line


def test_the_record_markers_are_not_part_of_the_tail(tmp_path):
    """The marker is the wrapper's record of how it ended. It was in the tail
    every reader shows, so the owner's answer ended with a machine line."""
    st = _run(tmp_path, "echo hello")
    assert st["exit_code"] == 0, st
    assert st["tail"], st
    assert not [ln for ln in st["tail"] if ln.startswith("SOLUS-EXIT")], st
    assert not [ln for ln in st["tail"] if ln.startswith("SOLUS-START")], st
    assert "hello" in "\n".join(st["tail"])


def test_a_job_that_left_no_status_says_what_its_log_holds(tmp_path):
    """The phone's shape. With the output gone the answer must say which of
    the three facts is true: nothing was written, the log could not be read
    back, or it holds bytes and no lines. It used to say none of them."""
    st = _run(tmp_path, "echo hello")
    jid = st["id"]
    # the log emptied, as if the child never got a line out
    open(st["log"], "wb").close()
    try:
        os.remove(st["exit_file"])
    except OSError:
        pass
    st2 = bgjob.status(jid, data_dir=str(tmp_path))
    assert st2["status"] == "gone", st2
    assert st2["exit_code"] is None, st2
    line = procs.notice(st2)
    assert "Its log is empty" in line, line
    assert "wrote nothing" in line, line
    # and the guess about restarts is not what carries the answer
    assert "the box may have restarted" in line  # the head still says it
    assert "Last lines" not in line, line


def test_a_marker_only_log_is_not_called_empty(tmp_path):
    """The start mark is a record, not output: a log holding only records has
    no lines to show, which is a different sentence from an empty log."""
    st = _run(tmp_path, "echo hello")
    with open(st["log"], "w") as f:
        f.write(bgjob.START_MARK + str(st["token"]) + "\n")
    try:
        os.remove(st["exit_file"])
    except OSError:
        pass
    st2 = bgjob.status(st["id"], data_dir=str(tmp_path))
    assert st2["tail"] == [], st2
    line = procs.notice(st2)
    assert "holds no lines I can show" in line, line


def test_an_unreadable_log_is_not_an_empty_one():
    """Three facts, three sentences: this one is a status dict because a log
    that cannot be read back is not something a test can arrange portably."""
    row = {"found": True, "id": "1-k1-1", "status": "gone", "exit_code": None,
           "bytes": 900, "log_readable": False, "tail": [], "command": "ls"}
    line = procs.notice(row)
    assert "could not be read back" in line, line
    assert "Its log is empty" not in line, line


def test_more_output_than_is_shown_is_said(tmp_path):
    """A tail is a truncation, and it was silent: a command that printed a
    page and one that printed four lines read the same."""
    st = _run(tmp_path, "seq 1 400")
    line = procs.notice(st)
    assert "400" in line, line
    assert "those are the last 6 lines" in line, line
    assert "the log is" in line and "bytes" in line, line


def test_a_capped_log_says_so_on_both_paths():
    """render() has always said it and the notice never did, so a capped
    job's answer to the owner looked complete."""
    row = {"found": True, "id": "1-k1-1", "status": "finished", "exit_code": 0,
           "bytes": bgjob.OUTPUT_CAP_MB * 1024 * 1024, "capped": True,
           "tail": ["one"], "command": "yes"}
    assert "cap" in procs.notice(row)
    assert "cap" in bgjob.render(row)


def test_render_shows_the_output_and_not_the_marker(tmp_path):
    st = _run(tmp_path, "echo hello")
    line = bgjob.render(st)
    assert "hello" in line, line
    assert "SOLUS-EXIT" not in line, line
    assert "Exit 0." in line, line


def test_a_task_is_not_closed_as_done_when_the_job_left_no_status(tmp_path):
    """The other half of #313: the row said done while the answer had been
    lost. Done needs a status the record actually holds."""
    app, srv = make_app(tmp_path, [])
    try:
        tid = app.store.task_create("list the files", "list them")
        row = {"id": "1-k1-1", "task": tid, "status": "gone",
               "exit_code": None}
        app._close_job_task(row, "no status")
        assert app.store.task_get(tid)["status"] == "failed"

        tid2 = app.store.task_create("list the files again", "list them")
        app._close_job_task({"id": "1-k1-2", "task": tid2,
                             "status": "finished", "exit_code": 0},
                            "finished")
        assert app.store.task_get(tid2)["status"] == "done"
    finally:
        srv.stop()
