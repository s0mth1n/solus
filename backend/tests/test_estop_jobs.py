"""The emergency stop halts detached commands too.

stop_all cancels front turns, queued turns, approval-waiting turns and worker
tasks. A start_command job runs in its own process, so it kept writing to his
disk after he hit stop - the one kind of work an emergency stop exists for that
survived it.
"""
import os
import time

import pytest

from solus import bgjob
from test_core import make_app, run


def test_stop_all_halts_a_running_background_job(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        rec = bgjob.start("sleep 30", data_dir=str(tmp_path),
                          cwd=str(tmp_path))
        jid = rec["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            st = bgjob.status(jid, data_dir=str(tmp_path))
            if st.get("status") == "running":
                break
            time.sleep(0.05)
        assert bgjob.status(jid, data_dir=str(tmp_path))["status"] == "running"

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
