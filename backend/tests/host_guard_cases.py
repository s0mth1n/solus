"""Cases tests/test_host_guard.py runs in a pytest of their own, so the
per-test guard in conftest is what judges them. Not collected by the suite
(the name does not start with test_); run only by that file."""
import os
import subprocess

import host_guard


def test_leaves_a_sleep_in_its_own_session():
    p = subprocess.Popen(["sleep", "300"], start_new_session=True)
    with open(os.environ["HOST_GUARD_CASE_PID"], "w") as fh:
        fh.write(str(p.pid))


def test_writes_under_a_live_path(tmp_path):
    live = os.environ["HOST_GUARD_CASE_LIVE"]
    host_guard.LIVE_PATHS = host_guard.LIVE_PATHS + (live,)
    try:
        os.makedirs(os.path.join(live, "made-by-a-test"))
    except PermissionError:
        pass                     # what a product path that catches it does


def test_cleans_up_after_itself():
    p = subprocess.Popen(["sleep", "300"], start_new_session=True)
    p.kill()
    p.wait()
