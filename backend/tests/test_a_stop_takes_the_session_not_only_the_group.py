"""A stop takes the command's session, not only the group of the pid it holds.

bwrap is started with --new-session and re-execs itself inside the sandbox with
setsid again, so the process that runs the command is not in the group of the
pid the registry keeps: killpg on that pid reaches the launcher, and the
launcher's death reparents the work to init. Measured on the runner as seven
teardown errors in one run (#88), each naming a live `bwrap` and its `sleep 30`
after a stop that had already reported the job stopped.

THE REPRODUCTION IS DETERMINISTIC ON PURPOSE. On a box that gives the sandbox
a pid namespace the whole tree dies with its init, so the real leak is a race
that lands one run in ten - the same reason the token-sweep test starts its
stand-in rather than waiting for the sandbox's init to appear. What is started
here is that shape: a launcher, a child in a session of its own, and a command
that carries no tag of its own. It is registered exactly as run() registers
one, and the stop that is asked to take it is the product's own.
"""
import os
import shlex
import signal
import subprocess
import time

from solus import shellrun


def _tree(tmp_path, scope):
    """A launcher whose work is in a session of its own.

    The setsid'd child writes its pid where the test can read it, because the
    command it becomes carries no tag: `sleep 30` is the same string in every
    test on the box, and a scan for the command would be a scan for the box.
    """
    pid_file = tmp_path / "stray"
    script = ("setsid /bin/sh -c %s & /bin/sh -c 'sleep 30'"
              % shlex.quote("echo $$ > %s; sleep 30" % shlex.quote(
                  str(pid_file))))
    root = subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True)
    shellrun._LIVE[root.pid] = root
    shellrun._SCOPE[root.pid] = scope
    deadline = time.monotonic() + 10
    stray = 0
    while time.monotonic() < deadline:
        if pid_file.exists() and pid_file.read_text().strip():
            stray = int(pid_file.read_text().strip())
            break
        time.sleep(0.02)
    assert stray, "the stand-in never started"
    return root, stray


def _alive(pid: int) -> bool:
    """Is this exact process still running? A zombie has exited already."""
    try:
        with open("/proc/%d/stat" % int(pid), "rb") as f:
            raw = f.read().decode(errors="replace")
    except OSError:
        return False
    return raw.rsplit(")", 1)[1].split()[0][:1] != "Z"


def _wait_gone(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.02)
    return not _alive(pid)


def _reap(*pids) -> None:
    """Nothing this test started outlives it, whatever it asserted."""
    for pid in pids:
        if not pid:
            continue
        for sig in (signal.SIGKILL,):
            try:
                os.killpg(os.getpgid(int(pid)), sig)
            except OSError:
                try:
                    os.kill(int(pid), sig)
                except OSError:
                    pass


def _forget(root) -> None:
    shellrun._LIVE.pop(root.pid, None)
    shellrun._SCOPE.pop(root.pid, None)


def test_a_stop_takes_the_command_in_a_session_of_its_own(tmp_path):
    """The defect: the launcher dies, the command does not, and the stop says
    stopped."""
    scope = "task:session-own"
    root, stray = _tree(tmp_path, scope)
    try:
        assert _alive(stray), "the stand-in did not start"
        detail = shellrun.kill_scopes_detail([scope])
        assert _wait_gone(stray), (
            "the stop reported %r stopped while the command in a session of "
            "its own was still running: %r" % (detail.get("n"), detail))
        assert detail["n"] == 1, detail
        assert detail["unstopped"] == [], detail
    finally:
        _reap(root.pid, stray)
        _forget(root)


def test_a_command_that_outlives_the_stop_is_not_counted(tmp_path, monkeypatch):
    """The count is the kernel's answer, not the launcher's.

    The session's own group is left unsignalled here, which is what a refused
    signal looks like from the stop's side. A stop that kills the launcher and
    cannot reach the work has not stopped the command, so it may not count it.
    """
    scope = "task:session-count"
    root, stray = _tree(tmp_path, scope)

    def only_the_launchers_group(members, sig):
        if not members:
            return False
        sid = members[0]["sid"]
        for m in members:
            if m["sid"] != sid:
                continue
            try:
                os.killpg(m["pgrp"], sig)
            except OSError:
                pass
        return True

    monkeypatch.setattr(shellrun, "_signal_tree", only_the_launchers_group,
                        raising=False)
    try:
        detail = shellrun.kill_scopes_detail([scope])
        assert _alive(stray), "the stray died, so this test proved nothing"
        assert detail["n"] == 0, detail
        assert detail["unstopped"] == [root.pid], detail
        assert stray in detail["pids"][0]["survivors"], detail
    finally:
        monkeypatch.undo()
        _reap(root.pid, stray)
        _forget(root)


def test_the_owners_stop_takes_the_session_too(tmp_path):
    """The emergency stop is the other path to the same process tree, and it
    may not answer with a count the kernel disagrees with either."""
    root, stray = _tree(tmp_path, "task:session-owner")
    try:
        assert _alive(stray), "the stand-in did not start"
        killed = shellrun.kill_running()
        assert _wait_gone(stray), (
            "the stop reported %r stopped while the command in a session of "
            "its own was still running" % killed)
        assert killed == 1, killed
        assert shellrun.last_unstopped() == [], shellrun.last_unstopped()
    finally:
        _reap(root.pid, stray)
        _forget(root)


def test_without_the_tree_read_the_command_outlives_the_stop(tmp_path,
                                                             monkeypatch):
    """The canfail: neuter the tree read and the same command survives.

    Without it the stop is back to the group of one pid, which is the product
    at main. So the tests above are measuring the read and not the box.
    """
    root, stray = _tree(tmp_path, "task:session-cantfail")
    real = shellrun._command_tree

    def only_the_pid(roots):
        out = real(roots)
        return {pid: [m for m in members if m["pid"] == pid]
                for pid, members in out.items()}

    monkeypatch.setattr(shellrun, "_command_tree", only_the_pid,
                        raising=False)
    try:
        shellrun.kill_scopes_detail(["task:session-cantfail"])
        assert _alive(stray), (
            "the command in its own session died without the tree read, so "
            "the stop above is not measuring it")
    finally:
        monkeypatch.undo()
        _reap(root.pid, stray)
        _forget(root)
