"""The emergency stop halts detached commands too.

stop_all cancels front turns, queued turns, approval-waiting turns and worker
tasks. A start_command job runs in its own process, so it kept writing to his
disk after he hit stop - the one kind of work an emergency stop exists for that
survived it.
"""
import os
import time

import pytest

from stick import bgjob

import waiting
from test_core import make_app, run


def test_stop_all_halts_a_running_background_job(tmp_path):
    app, srv = make_app(tmp_path, [])
    # THE JOB'S FOLDER IS NOT THE APP'S DATA FOLDER (12-17). A command whose
    # cwd covers the store is refused by the start guard - it could read the
    # store and the secrets file - and this fixture used to hand the same
    # folder for both, so bgjob.start refused and rec had no "id". The guard
    # is right; the fixture is the stale half. Do not move them back together.
    # the app's data dir stays where make_app put it, so stop_all's own
    # listing finds the job; only the command's folder moves, out of the
    # store's way
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    try:
        rec = bgjob.start("sleep 30", data_dir=str(tmp_path),
                          cwd=str(work))
        jid = rec["id"]
        # A BOUND, NOT THE EXPECTED TIME (flaky, 3 of 16 runs on 12-20). This
        # was `deadline = time.time() + 5`: five seconds is how long the start
        # takes on an idle box, so on a loaded runner the loop gave up while
        # the child was still coming up and the assertion read whatever the
        # record said in between ('gone', on the run that failed). The state is
        # the thing to wait for; 20s is a hundred times the real start and
        # still well under the 30s the command itself runs for, so a start
        # that is actually broken still fails.
        waiting.until(
            lambda: bgjob.status(jid, data_dir=str(tmp_path)).get("status") == "running",
            what=f"the job {jid} to report running")

        n = run(app.stop_all())

        st = bgjob.status(jid, data_dir=str(tmp_path))
        # the property that matters is that the process is gone, not the word
        # the record chose: status() reads the child's exit file, so a killed
        # job reports "finished" with the signal's exit code even though the
        # registry says stopped (worth its own row - the app would tell him it
        # finished when he stopped it)
        pid = int(st.get("pid") or 0)
        assert pid, st
        # _alive is the product's own test for "this pid is still my job": a
        # killed child can linger as a zombie whose os.kill(pid, 0) still
        # succeeds, but its command line no longer carries the marker
        assert not bgjob._alive(pid, st.get("token") or ""), st
        assert st["status"] != "running", st
        assert n >= 1, n
    finally:
        srv.stop()
