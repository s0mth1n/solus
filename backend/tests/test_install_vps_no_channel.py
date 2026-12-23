"""The install.sh cases whose clock is load-bearing.

test_an_install_with_no_working_channel_still_finishes pops STICK_TEST_FAST so
step 9 runs for real, and the fake service needs actual seconds to come up.
Shimming sleep to make it faster (measured 2026-12-16: scaled 50x, 2.76 s)
makes install.sh report "the service is up and did not stay healthy" and exit 1,
so the wait is part of what the case proves, not overhead. Keep it on real
sleeps.

test_the_preflight_runs_where_the_unit_runs is here for the same reason: it
runs the whole of step 9 for real, and with a scaled clock it reports the
service as gone and fails.

TWO CAUSES, ONE SENTENCE (main 12-16): "the service is up and did not stay
healthy" comes from a scaled clock AND from a fake service that leaves no pid,
and the second one was this file's own defect for a while - the fake systemctl
only logged, so the install's soak read an empty pid file and reported the
service gone when nothing had ever started it. It is fixed by starting a real
stand-in and writing its pid where the app would. If you speed these up by
scaling sleep again, you will see that same sentence and it will not be that
defect coming back - it will be the second health read landing before the
stand-in settles. Neither is a reason to shrink the soak to nothing: at ten
seconds the check still runs, at zero it does not.

Cost: over 95 s each on a 1 vCPU / 2 GB Linux sandbox (both were still running
when a 95 s cap killed them), so they are deliberately not in the fast file.
Run them on their own:

    pytest tests/test_install_vps_no_channel.py
"""
import os
import re
import subprocess
import textwrap

import pytest

from install_vps_support import *  # noqa: F401,F403


def _shim_systemd_run(bin_dir, tmp_path):
    """A systemd-run that proves the sandbox, the way the suite's other step-9
    cases shim it, and logs that it was asked.

    THE HOST'S SYSTEMD-RUN IS NOT PART OF THIS CASE (main 12-19). These two
    ran whatever systemd-run the host had: on a container with the binary and
    no running systemd it said "System has not been booted with systemd", the
    proof failed, and the install exited 1 for a reason that has nothing to do
    with a channel; on a laptop it would ask polkit. The proof itself is
    pinned in test_install_vps_defects.py; here it has to answer the same on
    every host."""
    log = tmp_path / "systemd-run.log"
    _shim(bin_dir, "systemd-run", f"""\
#!/bin/sh
echo "$@" >> {log}
printf 'sandbox: proven\\njob: ok\\n'
""")
    return log


def test_an_install_with_no_working_channel_still_finishes(tmp_path):
    """The proof box installed fine and exited 1, because health could not
    reach Telegram with a fake token. A channel he has to replace is not a
    failed install: the agent is up, the store opens, and the message says
    which of the two it is."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    # A FAKE SYSTEMD STILL HAS TO LEAVE A LIVE PID (main 12-16): the install's
    # soak check reads the pid the app writes when it starts, and a systemctl
    # that only exits 0 leaves an empty file, so the soak reports "it is gone
    # 120s after it started" about a service this harness never started. The
    # stand-in is a real process with its pid where the app would put it.
    pid_file = tmp_path / "root/var/lib/stick/data/stick.pid"
    _shim(bin_dir, "systemctl", f"""\
#!/bin/sh
case "$*" in
  *restart*|*start*)
    mkdir -p "{pid_file.parent}"
    sleep 600 >/dev/null 2>&1 &
    echo $! > "{pid_file}"
    ;;
esac
exit 0
""")
    _shim(bin_dir, "journalctl", '#!/bin/sh\necho "stick up"\nexit 0\n')
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    unit_log = _shim_systemd_run(bin_dir, tmp_path)
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")            # step 9 runs for real
    env["STICK_SOAK_SECONDS"] = "10"      # exercised, at a cost a test can pay
    try:
        r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=300)
    finally:
        try:
            os.kill(int(pid_file.read_text().strip()), 9)
        except (OSError, ValueError):
            pass
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "Stick is running" in out, out
    # the fake health says FAILED, so the install must say why and still finish
    assert "no channel can" in out, out
    assert "Put a working one in" in out, out
    assert "--uid=stick" in unit_log.read_text()   # the shim, not the host's
    manifest = tmp_path / "root/etc/stick/install-manifest.txt"
    assert manifest.read_text().splitlines()[0].startswith("# complete"), \
        manifest.read_text()


def test_the_preflight_runs_where_the_unit_runs(tmp_path):
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _shim(bin_dir, "runuser",
          '#!/bin/sh\n[ "$1" = "-u" ] && shift 2\n[ "$1" = "--" ] && shift\n'
          'exec "$@"\n')
    log = tmp_path / "systemctl.log"
    pid_file = tmp_path / "root/var/lib/stick/data/stick.pid"
    # A FAKE SYSTEMD STILL HAS TO LEAVE A LIVE PID (main 12-16): the install's
    # soak check reads the pid the app writes when it starts, and with a
    # systemctl that only logs, nothing ever writes one - so the soak read an
    # empty file and reported "it is gone 120s after it started" about a
    # service this harness never started.
    _shim(bin_dir, "systemctl", f"""\
#!/bin/sh
echo "$@" >> {log}
case "$*" in
  *restart*|*start*)
    mkdir -p "{pid_file.parent}"
    sleep 600 >/dev/null 2>&1 &
    echo $! > "{pid_file}"
    ;;
esac
exit 0
""")
    _shim(bin_dir, "journalctl", '#!/bin/sh\necho "stick up"\nexit 0\n')
    _venv_shim(bin_dir)
    unit_log = _shim_systemd_run(bin_dir, tmp_path)
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")            # step 9 runs for real
    env["STICK_SOAK_SECONDS"] = "10"      # exercised, at a cost a test can pay
    try:
        r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=300)
    finally:
        try:
            os.kill(int(pid_file.read_text().strip()), 9)
        except (OSError, ValueError):
            pass
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    # the preflight ran, from the prefix's backend dir
    assert "config ok" in out, out
    assert "No module named solus" not in out, out
    assert "Stick is running" in out, out
    assert "restart stick" in log.read_text()
    assert "--uid=stick" in unit_log.read_text()   # the shim, not the host's


def test_a_failed_health_does_not_finish_as_success(tmp_path):
    """A FAILED status is the agent itself not working. It used to fall into
    the sentence meant for a box with no channel - "the agent is up and its
    store opens", which is false - and exit 0."""
    repo = _repo(tmp_path, with_package=True, health="FAILED")
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "journalctl", '#!/bin/sh\necho "stick up"\nexit 0\n')
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")
    env["STICK_SOAK_SECONDS"] = "0"
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "reported itself broken" in out, out
    assert "the agent is up and its store opens, but no channel" not in out, out


def _rehearsal_env(tmp_path, repo, bin_dir, **extra):
    """The rehearsal path: no systemd, the installer starts the app itself.
    It is the path the repo's own tests and any box without systemd take, and
    it used to judge the install on --health's exit code."""
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST", None)
    env["STICK_NO_SYSTEMD"] = "1"
    env["STICK_SOAK_SECONDS"] = "0"
    env.update({k: str(v) for k, v in extra.items()})
    return env


def test_a_rehearsal_install_with_no_network_still_finishes(tmp_path):
    """TWO PATHS, ONE MEANING (12-17). The rehearsal path failed on
    --health's exit code while the production path judged the box on process
    up and store open. --health exits non-zero when Telegram is unreachable, so
    a working box with no route to Telegram was called broken by one path and
    finished by the other. The disagreement was the defect."""
    repo = _repo(tmp_path, with_package=True, health="degraded")
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    env = _rehearsal_env(tmp_path, repo, bin_dir)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "no channel can" in out, out


def test_a_rehearsal_install_with_a_rejected_token_still_finishes(tmp_path):
    """A bot token Telegram rejects is his to replace, not a failed install.
    The rehearsal path used to exit 1 on it; the line has to name it so he
    knows what to fix, without the install failing."""
    repo = _repo(tmp_path, with_package=True, health="degraded",
                 problem="no channel can reach it: telegram enabled but getMe "
                         "said error: Unauthorized")
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    env = _rehearsal_env(tmp_path, repo, bin_dir)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "Unauthorized" in out, out


def test_a_degraded_status_with_a_reachable_channel_is_not_called_unreachable(
        tmp_path):
    """THE CLOSING SENTENCE MUST NOT CONTRADICT A LINE ABOVE IT (main 12-17).

    A box printed "channel:   reachable (telegram getMe answered)" and then,
    two lines later, "no channel can reach it yet", because the closing
    sentence was chosen by the status rather than by the channel line. The
    status here is degraded for a different reason (the pulse bug), which is
    exactly the case that produced the contradiction.
    """
    repo = _repo(tmp_path, with_package=True, health="degraded",
                 channel="reachable (telegram getMe answered)",
                 problem="the agent has been up 0s and has not written a "
                         "pulse yet")
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    env = _rehearsal_env(tmp_path, repo, bin_dir)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "its channel answers" in out, out
    assert "no channel can" not in out, out
    assert "has not written a pulse yet" in out, out
