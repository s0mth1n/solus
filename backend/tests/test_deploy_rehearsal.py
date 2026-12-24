"""The deploy rehearses on a box that has never had Stick (12-16).

Until now the last mile of `deploy/install.sh` (preflight, start, "stick up",
health) could only run on his VPS: the test root skipped it and the smoke test
built its own config by hand. These two tests run it here, into an empty root,
with nothing of Stick in it.

The first is the rehearsal itself: install, first answer, a restart, an answer
after it. The second is the planted failure: a config that cannot pass the
preflight must stop the start rather than half-start it, which is exactly what
`ExecStartPre` does on the VPS.

A clone carries committed revisions only, so both rehearse the committed tree.
"""
import os
import shutil
import signal
import subprocess
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))   # backend/tests
REPO = os.path.dirname(os.path.dirname(HERE))       # the checkout
SCRIPT = os.path.join(REPO, "deploy", "install.sh")

# GIT MUST BE ALLOWED TO READ THE CHECKOUT THIS TEST MADE (12-17). install.sh
# clones the source tree as the user running the test; when the tree is owned by
# another user (a root-owned checkout, or the test run as a different user) git
# refuses with "detected dubious ownership" and exits 128 - which reads in the
# summary as an installer failure and is not one. Gate 7 hit that and read it as
# a root problem; it is git's ownership check, not install.sh's root check.
_SAFE_GIT = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "safe.directory",
    "GIT_CONFIG_VALUE_0": "*",
}


def _have_git():
    return shutil.which("git") is not None


@pytest.mark.skipif(not _have_git(), reason="git is needed for the clone")
def test_the_whole_deploy_runs_on_a_box_that_has_never_had_it():
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    from stick import rehearsal

    # the soak runs at a scale a test can afford (the CLI default is 120s);
    # the hang keeps its default, a poll that never answers at all, because
    # that is the case the client's 45s read timeout exists for
    result = rehearsal.run_rehearsal(fast_venv=True, timeout=420, soak=15)
    assert result["ok"], "\n".join(result["lines"])
    # and the things the row is about are the things that were checked
    for name in ("install.sh finished clean", 'the start reached "stick up"',
                 "config written for a VPS", "unit: restarts always, starts "
                 "on boot, not root, preflight first",
                 "health says the process is up",
                 "the owner's message got an answer",
                 "a message pushed while a poll was hanging still gets an "
                 "answer",
                 "the poll that hung was really served",
                 "health is up while the channel was hanging",
                 "still answering after 15s up",
                 "health is still up after the soak",
                 "the first answer survived the restart",
                 "a second message after the restart is answered too"):
        assert result["checks"].get(name), f"not checked: {name}"


@pytest.mark.skipif(not _have_git(), reason="git is needed for the clone")
def test_a_config_that_cannot_pass_the_preflight_stops_the_start(tmp_path):
    """The planted failure: no bot token, so the preflight must refuse."""
    pytest.importorskip("yaml")
    from stick import rehearsal

    # THE REF COMES FROM ONE PLACE (12-19). This test resolved its own branch
    # with the same `rev-parse --abbrev-ref HEAD` that rehearsal._source()
    # used, so on a detached checkout it asked the installer for a branch
    # named HEAD and died at the clone with exit 128 - before the preflight
    # this test exists to watch. _source() now answers with the commit there;
    # asking it here is what keeps the two from drifting apart again.
    src, branch, _head, _dirty = rehearsal._source()
    env = dict(os.environ)
    env.update(_SAFE_GIT)
    env.update({
        "STICK_ROOT": str(tmp_path / "root"),
        "STICK_REPO": src,
        "STICK_BRANCH": branch,
        "STICK_TEST_FAST": "1",
        "STICK_NO_SYSTEMD": "1",
        "STICK_TG_TOKEN": "",            # the failure being planted
        "STICK_TG_USER_ID": "424242",
        "NVIDIA_API_KEY": "not-a-key",
    })
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    assert r.returncode != 0, r.stdout
    out = r.stdout + r.stderr
    assert "preflight failed" in out, out
    assert "stick up" not in out
    assert not (tmp_path / "root/var/lib/stick/data/stick.pid").exists()


@pytest.mark.skipif(not _have_git(), reason="git is needed for the clone")
def test_a_caller_that_says_head_gets_the_commit_it_stands_on(tmp_path):
    """The word HEAD is not a branch, whoever says it (12-19).

    THE FALLBACK LIVED IN THE WRONG PLACE. install.sh already turned a
    detached checkout into its commit, but only inside `if [ -z "$BRANCH" ]`,
    so it helped a caller that said nothing and nobody else. The rehearsal
    said the word git gives it on a detached tree - `rev-parse --abbrev-ref
    HEAD` answers "HEAD" - and the run reached `git clone --branch HEAD` and
    died with "Remote branch HEAD not found", exit 128, before the venv
    existed. That cost the three tests above their assertions on the 12-19
    sweep.

    This asks the way that caller asked: STICK_BRANCH=HEAD, explicitly. The
    planted empty token stops the run at the preflight, so the step measured
    here is the clone; before the fix the run never reached the preflight.
    """
    pytest.importorskip("yaml")
    env = dict(os.environ)
    env.update(_SAFE_GIT)
    env.update({
        "STICK_ROOT": str(tmp_path / "root"),
        "STICK_REPO": REPO,
        "STICK_BRANCH": "HEAD",          # exactly what a detached caller says
        "STICK_TEST_FAST": "1",
        "STICK_NO_SYSTEMD": "1",
        "STICK_TG_TOKEN": "",            # stops the run at the preflight
        "STICK_TG_USER_ID": "424242",
        "NVIDIA_API_KEY": "not-a-key",
    })
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert "Remote branch HEAD not found" not in out, out[-2000:]
    assert "preflight failed" in out, out[-2000:]
    head = subprocess.run(["git", "-C", REPO, "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    assert head[:12] in out, out[-2000:]     # the commit it was standing on


@pytest.mark.skipif(not _have_git(), reason="git is needed for the clone")
def test_a_killed_install_does_not_leave_the_lock_held(tmp_path):
    """KILL, NOT REFUSE (12-17). Measured on wayset-gpu: an install SIGKILLed
    during the soak left the box saying "another install is running on this
    box" for up to two minutes, because the soak's sleep inherited fd 9 - the
    flock that says one install at a time - and outlived the installer. The
    daemon outliving the installer is intended and the incomplete manifest is
    honest; the held lock is the only lie in that picture."""
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    from stick import rehearsal, smoke

    tg = smoke.TelegramStub(initial=False)
    src, branch, _head, _dirty = rehearsal._source()
    root = tmp_path / "root"
    root.mkdir()
    env = dict(os.environ)
    env.update(_SAFE_GIT)
    env.update({
        "STICK_ROOT": str(root), "STICK_REPO": src, "STICK_BRANCH": branch,
        "STICK_NO_SYSTEMD": "1",
        "STICK_SOAK_SECONDS": "30",
        "STICK_TG_TOKEN": rehearsal.FAKE_TOKEN,
        "STICK_TG_USER_ID": str(rehearsal.OWNER_ID),
        "STICK_TG_API": tg.url,
        "NVIDIA_API_KEY": rehearsal.REHEARSAL_KEY,
        "STICK_REHEARSAL_KEY": rehearsal.REHEARSAL_KEY,
    })
    log = tmp_path / "install.log"
    with open(log, "wb") as f:
        # ITS OWN SESSION, SO THE KILL BELOW REACHES ITS CHILDREN (12-20). The
        # installer waits out the soak in a `sleep 5` and the health timeout in
        # a `sleep 60`; a SIGKILL takes the installer and leaves those, and the
        # suite's host guard counts a process still carrying this test's tag as
        # a leak - so on CI this test failed at teardown ("it left processes
        # running (killed now): sleep 5") with every assertion in it passing.
        # The daemon is started with `setsid -f`, so it is reparented to init,
        # is not in this group, and the assertion that it outlives the
        # installer still means what it says.
        proc = subprocess.Popen(["bash", SCRIPT], env=env, stdout=f,
                                stderr=subprocess.STDOUT, start_new_session=True)
    try:
        # wait until it is inside the soak, then kill it the way a flaky VPS
        # or an OOM reaper would
        # UP TO THREE MINUTES, AND NEVER A KILL BEFORE THE SOAK (12-24). The
        # wait was 30 s; on a loaded CI runner the install had not started the
        # daemon by then, the loop fell through, the kill landed before the
        # soak, and the test failed on a missing pid file - a different case
        # from the one it is about (main CI, 4 runs).
        reached = False
        for _ in range(720):
            text = log.read_text(errors="replace")
            if "waiting 30s and asking it again" in text:
                reached = True
                break
            if proc.poll() is not None:
                pytest.skip("the install finished before the soak: %s"
                            % text[-400:])
            time.sleep(0.25)
        assert reached, ("the install never reached its soak in three "
                         "minutes: %s" % log.read_text(errors="replace")[-600:])
        proc.kill()
        proc.wait(timeout=30)
        try:
            os.killpg(proc.pid, signal.SIGKILL)      # the soak's own sleep
        except OSError:
            pass
        time.sleep(1.0)
        lock = root / "var/lock/stick-install.lock"
        assert lock.exists(), "the install lock was never made"
        free = subprocess.run(["flock", "-n", str(lock), "true"],
                              capture_output=True, timeout=10)
        assert free.returncode == 0, (
            "the lock is still held after the installer was killed: %s"
            % log.read_text(errors="replace")[-600:])
        pid_file = root / "var/lib/stick/data/stick.pid"
        assert pid_file.exists(), "the daemon should have been started"
        daemon = int(pid_file.read_text().strip())
        alive = subprocess.run(["kill", "-0", str(daemon)],
                               capture_output=True, timeout=10)
        assert alive.returncode == 0, (
            "the daemon started by the killed install is gone; it is meant to "
            "outlive the installer")
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        pid_file = root / "var/lib/stick/data/stick.pid"
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text().strip()), 9)
            except (OSError, ValueError):
                pass


def test_the_install_leaves_no_installer_process_behind(tmp_path):
    """A leftover installer holding a live daemon is a leak, not a slow test.

    The no-systemd path starts the agent itself, and with a bare `setsid ... &`
    a fork of install.sh stayed alive afterwards waiting on that agent: the
    install printed its last line and returned, and a `bash install.sh` was
    still there minutes later. Every rehearsal of the deploy hung on it, and on
    a box where the agent died at once the same wait ended instead - the same
    test failing at 15s on one lane and blocking forever on another.
    """
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    from stick import rehearsal, smoke

    tg = smoke.TelegramStub(initial=False)
    src, branch, _head, _dirty = rehearsal._source()
    root = tmp_path / "root"
    root.mkdir()
    env = dict(os.environ)
    env.update(_SAFE_GIT)
    env.update({
        "STICK_ROOT": str(root), "STICK_REPO": src, "STICK_BRANCH": branch,
        "STICK_NO_SYSTEMD": "1", "STICK_TEST_FAST": "1",
        "STICK_SOAK_SECONDS": "0",
        "STICK_TG_TOKEN": rehearsal.FAKE_TOKEN,
        "STICK_TG_USER_ID": str(rehearsal.OWNER_ID),
        "STICK_TG_API": tg.url,
        "NVIDIA_API_KEY": rehearsal.REHEARSAL_KEY,
        "STICK_REHEARSAL_KEY": rehearsal.REHEARSAL_KEY,
        "PYTHONUNBUFFERED": "1",
    })
    # to a FILE, not a pipe: on the broken code a leftover installer holds the
    # write end of a capture pipe, and the test would block instead of
    # reporting the survivor it exists to find
    log = tmp_path / "install.log"
    with open(log, "wb") as f:
        r = subprocess.run(["bash", SCRIPT], env=env, stdout=f,
                           stderr=subprocess.STDOUT, timeout=120)
    out = log.read_text(errors="replace")
    # it returns, and it says it finished rather than hanging in the start
    assert r.returncode == 0, out[-3000:]
    assert "rehearsal run finished" in out, out[-3000:]
    # and nothing of the install is still running: the agent may outlive it,
    # the installer may not
    survivors = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                cmd = f.read().decode("utf-8", "replace").replace("\0", " ")
            # the installer's own cmdline names the script, not the root, so
            # the root is found in its environment
            with open("/proc/%s/environ" % pid, "rb") as f:
                environ = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        if "install.sh" in cmd and str(root) in environ:
            survivors.append((pid, cmd.strip()))
    # the agent this install started is this test's to clean up: it is meant
    # to outlive the installer, and it must not outlive the test
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                cmd = f.read().decode("utf-8", "replace").replace("\0", " ")
        except OSError:
            continue
        if str(root) in cmd and ("-m stick" in cmd or "-m solus" in cmd):
            try:
                os.kill(int(pid), 9)
            except OSError:
                pass
    assert not survivors, survivors
