"""The install.sh cases whose clock is load-bearing.

test_an_install_with_no_working_channel_still_finishes pops SOLUS_TEST_FAST so
step 9 runs for real, and the fake service needs actual seconds to come up.
Shimming sleep to make it faster (measured 2026-12-16: scaled 50x, 2.76 s)
makes install.sh report "the service is up and did not stay healthy" and exit 1,
so the wait is part of what the case proves, not overhead. Keep it on real
sleeps.

test_the_preflight_runs_where_the_unit_runs is here for the same reason: it
runs the whole of step 9 for real, and with a scaled clock it reports the
service as gone and fails.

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


def test_an_install_with_no_working_channel_still_finishes(tmp_path):
    """The proof box installed fine and exited 1, because health could not
    reach Telegram with a fake token. A channel he has to replace is not a
    failed install: the agent is up, the store opens, and the message says
    which of the two it is."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "journalctl", '#!/bin/sh\necho "solus up"\nexit 0\n')
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    env.pop("SOLUS_TEST_FAST")            # step 9 runs for real
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "Solus is running" in out, out
    # the fake health says FAILED, so the install must say why and still finish
    assert "no channel can" in out, out
    assert "Put a working one in" in out, out
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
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
    _shim(bin_dir, "systemctl", f'#!/bin/sh\necho "$@" >> {log}\nexit 0\n')
    _shim(bin_dir, "journalctl", '#!/bin/sh\necho "solus up"\nexit 0\n')
    _venv_shim(bin_dir)
    env = _env(tmp_path, repo, bin_dir)
    env.pop("SOLUS_TEST_FAST")            # step 9 runs for real
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    # the preflight ran, from the prefix's backend dir
    assert "config ok" in out, out
    assert "No module named solus" not in out, out
    assert "Solus is running" in out, out
    assert "restart solus" in log.read_text()
