"""The suite's own guard against changing the box it runs on (12-19).

tests/host_guard.py refuses writes under live paths and finds processes a test
left running; conftest fails the test that did either. These pin both halves:
the pieces on their own, and the whole of it judging real cases in a pytest of
its own, because a guard nobody has seen fire is not one.
"""
import os
import signal
import subprocess
import sys
import time

import pytest

import host_guard
from solus import shellrun

HERE = os.path.dirname(os.path.abspath(__file__))


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return fh.read().rsplit(b")", 1)[-1].split()[0] != b"Z"
    except OSError:
        return False


def test_the_guard_covers_the_products_own_workspace_default():
    """The live folder is whatever the product defaults to, not a copy that
    can drift from it."""
    assert host_guard.live(shellrun.WORKSPACE_DEFAULT_HOST)
    assert host_guard.live(shellrun.WORKSPACE_DEFAULT_HOST + "/.solus-out/x")
    assert host_guard.live("/var/lib/solus/data/solus.db")
    assert not host_guard.live("/var/lib/solus-workshop")
    assert not host_guard.live("/tmp/var/lib/solus-work")


def test_a_write_under_a_live_path_is_refused_and_recorded(tmp_path,
                                                           monkeypatch):
    live = str(tmp_path / "live")
    monkeypatch.setattr(host_guard, "LIVE_PATHS",
                        host_guard.LIVE_PATHS + (live,))
    n = len(host_guard.HITS)
    try:
        for touch in (lambda: os.makedirs(os.path.join(live, "a")),
                      lambda: open(os.path.join(live, "f"), "w"),
                      lambda: subprocess.run(["true"], cwd=live)):
            with pytest.raises(PermissionError) as exc:
                touch()
            assert "live path" in str(exc.value), exc.value
        assert not os.path.exists(live)
        assert [e for e, _ in host_guard.HITS[n:]] == [
            "os.mkdir", "open", "subprocess.Popen"], host_guard.HITS[n:]
    finally:
        del host_guard.HITS[n:]       # seen here; not this test's failure


def test_a_read_of_a_live_path_is_not_a_write():
    n = len(host_guard.HITS)
    os.path.isdir(shellrun.WORKSPACE_DEFAULT_HOST)
    try:
        open(os.path.join(shellrun.WORKSPACE_DEFAULT_HOST, "x")).close()
    except OSError:
        pass
    assert host_guard.HITS[n:] == []


@pytest.mark.skipif(not host_guard.can_see_processes(), reason="needs /proc")
def test_a_process_in_its_own_session_is_still_found_and_killed():
    """The score audit's shape: a child in a session of its own, and its own
    child, reparented away from the test once its parent exits."""
    tag = os.environ[host_guard.TAG_VAR]
    sh = subprocess.run(["sh", "-c", "setsid sleep 300 >/dev/null 2>&1 & "
                         "echo $!"], capture_output=True, text=True)
    pid = int(sh.stdout.strip())
    assert pid in host_guard.tagged(tag)
    said = host_guard.reap(tag, grace=0)
    assert any(s.startswith(f"{pid} ") and "sleep 300" in s for s in said), said
    for _ in range(50):
        if not _alive(pid):
            break
        time.sleep(0.05)
    assert not _alive(pid)


@pytest.mark.skipif(not host_guard.can_see_processes(), reason="needs /proc")
def test_the_guard_fails_the_test_that_did_it(tmp_path):
    pid_file = tmp_path / "pid"
    live = tmp_path / "live"
    env = dict(os.environ, HOST_GUARD_CASE_PID=str(pid_file),
               HOST_GUARD_CASE_LIVE=str(live))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q",
                        "-p", "no:cacheprovider", "-p", "no:randomly",
                        os.path.join(HERE, "host_guard_cases.py")],
                       cwd=os.path.dirname(HERE), env=env,
                       capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    pid = int(pid_file.read_text())
    try:
        assert r.returncode != 0, out
        assert "left processes running (killed now)" in out, out
        assert "sleep 300" in out, out
        assert "touched a live path (refused)" in out, out
        assert not live.exists(), out
        assert "3 passed, 2 errors" in out, out
        assert not _alive(pid), out
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
