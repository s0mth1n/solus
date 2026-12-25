"""A job the sandbox refused to set up read as a job that ended (live 12-19).

On the deployed box a background `sleep 300` was started and two seconds later
the watcher said it had run for 2s over this line, from the job's own log:

    bwrap: Can't chdir to /var/lib/stick-work/.stick-out/w40: Permission denied

The command never ran. The task row was stored done, and the sentence he was
given was that the command "was started in the background and has completed.
The sandbox reported it finished without an exit status (the bwrap permission
message is an infrastructure constraint, not a task failure)."

Every part of that came from the product. `status()` had no state for a job
that never started, so the job fell to "gone": not running any more, no exit
status. `render()` told the model exactly that - the job ended, only the code
was missing - and `render_list()` and the death notice in `procs.py` said
"finished" wherever the state was not one of the two they knew. A job with no
exit code could read as a finished one in all four places.

The proof that the command was never reached is the wrapper's own first line:
the shell prints STICK-START:<token> before it runs anything, so a log without
it is a log of a job that did not run, and the bwrap line in the same file says
why. That is `not_started`, and no surface may turn it into an ending.

The fake rule from tonight applies to the fixtures here: the planted log is the
live log's own text and the planted row is the shape start() writes, so nothing
in this file can count a refused call as a delivered one.
"""
import json
import os
import time

from stick import bgjob, procs, tools
from test_core import make_app, run

LIVE = ("bwrap: Can't chdir to /var/lib/stick-work/.stick-out/w40: "
        "Permission denied")
JID = "1797000000-k100-12345"
TOKEN = bgjob.MARKER + JID


def _planted(data_dir, log_text, mark=True, status="running",
             jid=JID, token=TOKEN):
    """A registry row and its log, in the shape start() writes them.

    `mark=False` is a row started by a build whose wrapper had no start line:
    the absence of the mark means nothing there, and it must not be read as
    one.
    """
    logs = os.path.join(str(data_dir), "bg")
    os.makedirs(logs, exist_ok=True)
    log = os.path.join(logs, f"{jid}.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write(log_text)
    row = {"id": jid, "command": "sleep 300", "pid": 0, "token": token,
           "started": time.time() - 2, "log": log,
           "exit_file": os.path.join(logs, f"{jid}.exit"),   # never written
           "status": status, "sandboxed": True}
    if mark:
        row["start_mark"] = True
    with open(os.path.join(str(data_dir), "bg_jobs.json"), "w",
              encoding="utf-8") as f:
        json.dump({jid: row}, f)
    return jid


def _ws(store: str) -> str:
    p = os.path.join(store, "ws")
    os.makedirs(p, exist_ok=True)
    return p


def _wait(jid, data_dir, want, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == want:
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


# ---- 1. what the tool returns to the model -------------------------------

def test_the_tool_does_not_hand_the_model_an_ending(tmp_path):
    """command_status is the surface the worker reads, and it is where the
    live sentence came from. What it returns must say the command did not
    run, and must not carry a word that reads as a finish."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    try:
        jid = _planted(app.cfg.data_dir, LIVE + "\n")
        ctx = tools.ToolContext(app.cfg, app.store)
        out = run(tools.run_tool("command_status", {"id": jid}, ctx, app))
    finally:
        srv.stop()
    assert "It never started" in out, out
    assert "the command did not run" in out, out
    # the evidence is the sandbox's own line, kept verbatim
    assert LIVE in out, out
    for word in ("Finished", "completed", "may have restarted"):
        assert word not in out, (word, out)


def test_the_state_is_its_own_and_says_the_folder(tmp_path):
    jid = _planted(str(tmp_path), LIVE + "\n")
    st = bgjob.status(jid, data_dir=str(tmp_path))
    assert st["status"] == "not_started", st
    assert st["reason"] == "not_started", st
    assert st["exit_code"] is None, st
    assert LIVE in st["refusal"], st
    line = bgjob.render(st)
    assert "the sandbox refused its working folder" in line, line
    # a job that never ran says nothing about the sandbox it would have run in
    assert "Ran inside the sandbox" not in line, line


# ---- 2. the row's fall-through ------------------------------------------

def test_no_state_reads_as_finished_without_an_exit_code():
    """The two maps that fell through: render's head default and the listing's
    else branch. Neither may claim a finish for a state nothing proved."""
    line = bgjob.render({"found": True, "status": "something_new"})
    assert "Finished" not in line, line
    assert "cannot say whether the command ran" in line, line
    listed = bgjob.render_list([{"id": "1", "status": "something_new",
                                 "command": "sleep 300"}])
    row = [ln for ln in listed.splitlines() if ln.startswith("#1")][0]
    assert row.startswith("#1 not finished: no exit status"), listed


def test_the_listing_names_a_job_that_did_not_start(tmp_path):
    _planted(str(tmp_path), LIVE + "\n")
    listed = bgjob.render_list(bgjob.overview(str(tmp_path)))
    assert "did not start" in listed, listed
    assert "finished" not in listed.lower(), listed


def test_the_death_notice_has_no_run_time_and_no_finish():
    """The watcher line, two seconds after the start: it said "Ran for 2s"
    over a command that never ran."""
    row = {"id": "1", "status": "not_started", "exit_code": None,
           "reason": "not_started", "refusal": LIVE, "started": 1000.0,
           "ended": 1002.0, "command": "sleep 300",
           "tail": [LIVE]}
    line = procs.notice(row)
    assert "did not start" in line, line
    assert "the command did not run" in line, line
    assert "Ran for" not in line, line
    assert "It ran" not in line, line
    assert "finished" not in line.lower(), line


def test_the_notice_for_a_state_with_no_code_is_not_a_finish():
    """procs.notice read `code in (0, None)` and said "finished." for both."""
    line = procs.notice({"id": "1", "status": "finished", "exit_code": None,
                         "reason": "", "command": "sleep 300", "tail": []})
    assert "finished" not in line.lower(), line
    assert "cannot say whether the command ran" in line, line


def test_the_watcher_announces_it_once_and_the_summary_names_it(tmp_path):
    d = str(tmp_path)
    jid = _planted(d, LIVE + "\n")
    first = procs.observe(d)
    assert len(first) == 1, first
    assert first[0]["status"] == "not_started", first
    assert "did not start" in procs.notice(first[0]), procs.notice(first[0])
    # the ending it recorded is the true one: the registry a restart reads
    # must not say the job was lost, because nothing was ever running
    with open(os.path.join(d, "bg_jobs.json"), encoding="utf-8") as f:
        assert json.load(f)[jid]["status"] == "not_started"
    # said once: the ending is marked, so the same job is not announced again
    assert procs.observe(d) == [], procs.observe(d)
    assert "did not start" in procs.summary(d), procs.summary(d)


def test_a_refusal_is_not_reported_as_the_command_exit(tmp_path):
    """The status a refused launcher leaves behind is not the command's: with
    an exit file on disk and no start mark, the refusal still wins."""
    d = str(tmp_path)
    jid = _planted(d, LIVE + "\n")
    with open(os.path.join(d, "bg", f"{jid}.exit"), "w",
              encoding="utf-8") as f:
        f.write("1")
    st = bgjob.status(jid, data_dir=d)
    assert st["exit_code"] == 1, st
    assert st["status"] == "not_started", st
    line = bgjob.render(st)
    assert "Exit 1" not in line, line
    assert "the command did not run" in line, line


# ---- the other direction: the mark is written, and a look-alike is not one

def test_a_real_job_writes_the_mark_and_still_finishes(tmp_path):
    """The absence of the mark is only evidence because the product writes it.
    A real job: the mark is in its log, it is not shown to him, and the job
    still reads as finished with its own exit code."""
    d = str(tmp_path)
    rec = bgjob.start("echo hi", data_dir=d, cwd=_ws(d))
    st = _wait(rec["id"], d, "finished")
    assert st["status"] == "finished", st
    assert st["exit_code"] == 0, st
    with open(os.path.join(d, "bg", rec["id"] + ".log"), encoding="utf-8") as f:
        log = f.read()
    assert (bgjob.START_MARK + rec["token"]) in log, log
    assert not any(ln.startswith(bgjob.START_MARK) for ln in st["tail"]), st


def test_a_command_that_prints_a_bwrap_line_has_still_started(tmp_path):
    """The false positive the mark closes: a command whose own output begins
    with bwrap's prefix ran, and its mark says so."""
    d = str(tmp_path)
    rec = bgjob.start(f"echo \"{LIVE}\"", data_dir=d, cwd=_ws(d))
    st = _wait(rec["id"], d, "finished")
    assert st["status"] == "finished", st
    assert st["exit_code"] == 0, st


def test_a_row_from_an_older_build_keeps_its_own_wording(tmp_path):
    """Rows started before the mark existed have no mark in their log, and a
    missing mark must not be read as a refusal: their wording is unchanged."""
    jid = _planted(str(tmp_path), "working...\n", mark=False)
    st = bgjob.status(jid, data_dir=str(tmp_path))
    assert st["status"] == "gone", st
    assert "may have restarted" in bgjob.render(st), bgjob.render(st)
