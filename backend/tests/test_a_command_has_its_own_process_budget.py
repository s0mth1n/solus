"""A sandboxed command's process limit is its own, not a share of the user's.

RLIMIT_NPROC counts every process of the user, so a limit of "16 more than the
user has now" failed the command's forks as soon as the app or another job
grew after it started: bwrap's own clone first ("Creating new namespace
failed: Resource temporarily unavailable"). Reproduced 12-23 as an ordinary
user: a budget of 16 failed when the app made 100 threads after the command
started, and passed without them. Main's CI showed it in 7 of 22 runs."""
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time

import pytest

from stick import shellrun


def _bwrap_argv():
    return ["/usr/bin/setpriv", "--clear-groups", "/usr/bin/bwrap",
            "--new-session", "--die-with-parent", "--unshare-pid",
            "--", "/bin/sh", "-c", "echo hi"]


def test_the_budget_moves_inside_the_sandbox(monkeypatch):
    monkeypatch.setattr(shellrun, "_kernel_counts_processes_per_namespace",
                        lambda: True)
    monkeypatch.setattr(shellrun.shutil, "which",
                        lambda n: "/usr/bin/prlimit" if n == "prlimit" else None)
    argv, pre = shellrun.own_process_budget(_bwrap_argv(), "/usr/bin/bwrap", 16)
    assert pre == 0, "the preexec still sets the shared limit"
    at = argv.index("/usr/bin/bwrap")
    dash = argv.index("--")
    assert "--unshare-user" in argv[at + 1:dash], argv
    assert argv[dash + 1:dash + 3] == ["/usr/bin/prlimit", "--nproc=16"], argv
    assert argv[dash + 3:] == ["/bin/sh", "-c", "echo hi"], argv
    assert argv[:at] == ["/usr/bin/setpriv", "--clear-groups"], argv


def test_an_old_kernel_keeps_the_old_limit(monkeypatch):
    monkeypatch.setattr(shellrun, "_kernel_counts_processes_per_namespace",
                        lambda: False)
    argv, pre = shellrun.own_process_budget(_bwrap_argv(), "/usr/bin/bwrap", 16)
    assert argv == _bwrap_argv() and pre == 16


def test_no_budget_asked_changes_nothing():
    argv, pre = shellrun.own_process_budget(_bwrap_argv(), "/usr/bin/bwrap", 0)
    assert argv == _bwrap_argv() and pre == 0


PROBE = textwrap.dedent("""
    import os, sys, threading, time, tempfile
    sys.path.insert(0, sys.argv[1])
    from stick import shellrun
    ws = tempfile.mkdtemp(prefix="np_"); dd = tempfile.mkdtemp(prefix="npd_")
    stop = threading.Event()
    def grow():
        time.sleep(0.8)
        for _ in range(100):
            threading.Thread(target=stop.wait, daemon=True).start()
    threading.Thread(target=grow, daemon=True).start()
    out = open(os.path.join(ws, "out.txt"), "w+")
    rc, note = shellrun.run(
        "sleep 2; for i in 1 2 3; do sleep 0.1 & done; wait; echo done",
        ws, 30, out, nproc=16, sandbox=True, data_dir=dd)
    out.seek(0)
    print("RC", rc, repr(out.read()[-300:]), note[:200])
    stop.set()
""")


@pytest.mark.skipif(os.geteuid() == 0,
                    reason="root is not held to RLIMIT_NPROC")
def test_the_app_growing_does_not_fail_the_command(tmp_path):
    if shellrun.sandbox_state().get("state") != "passed":
        pytest.skip("no proven bubblewrap sandbox on this box")
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.run([sys.executable, "-c", PROBE, backend],
                       capture_output=True, text=True, timeout=120)
    assert "RC 0 'done" in p.stdout, (p.stdout, p.stderr[-500:])
