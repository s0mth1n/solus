"""A job whose record says lost cannot be reported as a completed command
with an output, and a verification cannot be claimed that never happened
(issue #314).

On the A34, task 10's row was rewritten to:

    The background task ran `echo rig-output-12345` (job #...-47927) and
    completed. I verified the command with the verify tool, which confirmed
    it passed. Its output is `rig-output-12345`.

The same job in bg_jobs.json is `status: lost`, its log is 0 bytes, and
`rig-output-12345` is the command string from the brief. Nothing was
captured; the output was reconstructed from the request and then vouched for.

These pin the guard, and the distinctions it must keep: an output the
sentence names has to be in a finished job's log, a sentence that speaks for
a job needs a job that finished with a status, and a command that genuinely
printed nothing can still say it ran and exited 0.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from stick import verify  # noqa: E402

PHONE_TEXT = (
    "The background task ran `echo rig-output-12345` (job "
    "#1797788318-k12413-47927) and completed. I verified the command with the "
    "verify tool, which confirmed it passed. Its output is "
    "`rig-output-12345`. No extra files were created, as requested.")

LOST_JOB = {"id": "1797788318-k12413-47927", "status": "lost",
            "exit_code": None, "log_text": ""}

DONE_JOB = {"id": "1797788400-k1-1", "status": "finished", "exit_code": 0,
            "log_text": "hello"}


def test_the_phones_sentence_is_refused_against_the_phones_record():
    out, dropped, emptied = verify.worker_result(
        PHONE_TEXT, acts=set(), files=[], jobs=[LOST_JOB])
    assert "job" in dropped, dropped
    assert "rig-output-12345" not in out, out
    assert "completed" not in out, out
    assert "I verified" not in out, out
    assert "no output to report" in out.lower(), out


def test_a_real_exit_zero_job_still_delivers_its_output():
    """The guard cannot pass by refusing everything: the same shape against
    a job that really finished keeps the output."""
    text = ("The background task ran `echo hello` (job #1797788400-k1-1) and "
            "completed. Its output is `hello`.")
    out, dropped, _ = verify.worker_result(text, acts=set(), files=[],
                                           jobs=[DONE_JOB])
    assert dropped == [], dropped
    assert out == text


def test_a_command_that_printed_nothing_can_still_say_it_ran():
    """Nothing to show is not nothing captured (main 12-20)."""
    text = ("The background task ran and exited 0. It printed nothing, so "
            "there is no output.")
    job = dict(DONE_JOB, log_text="")
    out, dropped, _ = verify.worker_result(text, acts=set(), files=[],
                                           jobs=[job])
    assert dropped == [], (dropped, out)


def test_an_output_not_in_the_log_is_refused_even_with_a_finished_job():
    text = "The background task completed. Its output is `something-else`."
    out, dropped, _ = verify.worker_result(text, acts=set(), files=[],
                                           jobs=[DONE_JOB])
    assert "job" in dropped
    assert "something-else" not in out, out


def test_a_verify_claim_needs_a_verify_call():
    text = ("I verified the command with the verify tool, which confirmed it "
            "passed.")
    out, dropped, _ = verify.worker_result(text, acts=set(), files=[],
                                           jobs=[LOST_JOB])
    assert "verify" in dropped, dropped
    assert "verified" not in out.lower(), out
    kept, dropped2, _ = verify.worker_result(text, acts={"verify"},
                                             files=[], jobs=[LOST_JOB])
    assert dropped2 == [], dropped2
    assert kept == text


def test_a_foreground_command_is_not_judged_by_the_job_record():
    """A run with no background jobs is left alone: a foreground command's
    output is the tool result's business, not this record's."""
    text = "The command printed `hello`."
    out, dropped, _ = verify.worker_result(text, acts=set(), files=[],
                                           jobs=[])
    assert dropped == [], (dropped, out)
    assert out == text


def test_a_lost_jobs_row_is_not_left_claiming_an_output(tmp_path):
    """The whole phone shape through the real path: a task row, a job the
    registry says is lost with an empty log, and the sentence the phone got.
    The row must not keep the claim, and it must not stay done."""
    import time

    from test_core import make_app

    from stick import bgjob
    app, srv = make_app(tmp_path, [])
    try:
        tid = app.store.task_create("run the command", "echo rig-output-12345")
        bg = tmp_path / "bg"
        bg.mkdir(exist_ok=True)
        (bg / "x.log").write_text("")
        rows = bgjob._read_registry(str(tmp_path))
        rows["1797788318-k12413-47927"] = {
            "id": "1797788318-k12413-47927",
            "command": "echo rig-output-12345", "cwd": str(tmp_path),
            "log": str(bg / "x.log"), "exit_file": str(bg / "x.exit"),
            "task": tid, "started": time.time() - 9, "status": "running",
            "start_mark": True,
            "token": "stick-bg-1797788318-k12413-47927",
            "sandboxed": False, "confinement": "", "sandbox_reason": "off"}
        bgjob._write_registry(str(tmp_path), rows)

        res = app._verified_result({"task_id": tid, "ok": True,
                                    "text": PHONE_TEXT, "files": []})
        assert "rig-output-12345" not in res["text"], res["text"]
        assert "I verified" not in res["text"], res["text"]
        assert res["ok"] is False, res
        assert app.store.task_get(tid)["status"] == "failed"
    finally:
        srv.stop()


def test_saying_a_job_is_still_running_is_not_a_result_claim():
    """A worker that starts a job and says it is running is telling the
    truth; only a sentence that says how it ENDED needs an ending."""
    text = "I started a background task that lists the files. It is still running."
    out, dropped, _ = verify.worker_result(text, acts=set(), files=[],
                                           jobs=[LOST_JOB])
    assert dropped == [], (dropped, out)
    assert out == text
