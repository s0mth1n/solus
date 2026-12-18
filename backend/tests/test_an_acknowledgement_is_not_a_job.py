"""The acknowledgement of a background job is a claim, and it was unbacked.

Live 12-18: he asked for "run this in the background: sleep 300". Task 43 was
created, never started a process, and he read, half a second apart:

  702 "Working on this in the background: sleep now. I'll send you the result
       when it's done."
  703 "No background job was started. I have not started it, and nothing in
       this run did."

Both sentences were individually honest and together they were worse than
either, because 702 is the one he reads first.

Two holes, and the second is the one worth the test: _job_claim_backed
returned True for a sentence that named NO id whenever the box had ANY job in
its registry, so the acknowledgement was validated against an unrelated row -
or against the very task it was describing. A check that can never fail is
not a check.

The acknowledgement also had to be a claim at all: it carries no id and no
state word the class test takes, so the guard never classified it and never
looked at it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import agent as A  # noqa: E402
from test_core import make_app  # noqa: E402

ACK = ("Working on this in the background: sleep now. I'll send you the "
       "result when it's done.")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 4})
    return app, srv


def test_the_acknowledgement_is_a_job_claim():
    """The sentence that starts the job is the same claim in the present
    tense: the family has to cover it or the guard never sees it."""
    for s in (ACK,
              "I'm working on that in the background.",
              "I've put it in the background.",
              "It's running in the background now."):
        assert A._claim_class(s) == "job", s


def test_a_denial_is_still_not_a_claim():
    """The guard's wanted answer must keep passing: a denial is not a claim."""
    for s in ("I have not started it.",
              "No background job was started.",
              "Nothing is running in the background."):
        assert A._claim_class(s) != "job", s


def test_an_acknowledgement_with_no_id_is_not_backed_by_some_other_job(tmp_path):
    """THE LINE THAT BROKE IT: any job in the registry backed a sentence
    about no job in particular."""
    app, srv = _app(tmp_path)
    try:
        app._job_rows = lambda: {"7": {"id": 7, "command": "make"}}
        assert app._job_claim_backed(ACK) is False, \
            "another job's row backed the acknowledgement"
        # this turn's own start is the record that does back it
        assert app._job_claim_backed(ACK, {"start_command"}) is True
        # a sentence that names a job is still settled by its id
        assert app._job_claim_backed("Job 7 is running.") is True
        assert app._job_claim_backed("Job 9 is running.") is False
    finally:
        srv.stop()

def test_a_job_the_worker_started_backs_the_acknowledgement(tmp_path):
    """THE LIVE SHAPE THAT BROKE THE FIRST FIX (12-19): the front's acts never
    hold a worker's start_command, so an acts test called a running job
    unbacked and told him three times that nothing had been started while the
    process ran. The registry, scoped to this turn, is the backing."""
    app, srv = _app(tmp_path)
    try:
        now = 1_800_000_000.0
        app._job_rows = lambda: {
            "521996": {"id": "521996", "command": "sleep 45",
                       "started": now + 1, "status": "running"}}
        # the turn began a moment before the job was created
        assert app._job_claim_backed(ACK, set(), since=now) is True
        # a job from before this turn is not this turn's backing
        assert app._job_claim_backed(ACK, set(), since=now + 5) is False
        # and with no window and no act, it stays unbacked
        assert app._job_claim_backed(ACK, set()) is False
    finally:
        srv.stop()

def test_the_turn_window_comes_from_his_message(tmp_path):
    """The window is his ask, not the front's act record: a worker's job
    starts after the message that asked for it."""
    app, srv = _app(tmp_path)
    try:
        mid = app.store.add_message("front", "user",
                                    "run this in the background: sleep 45")
        assert mid, "no message row to read the window from"
        row = app.store.db.execute(
            "SELECT ts FROM messages WHERE id=?", (mid,)).fetchone()
        got = app._turn_since(mid)
        assert got == float(row["ts"]), (got, row["ts"])
        assert got > 0
        assert app._turn_since(999999) == 0.0
    finally:
        srv.stop()
