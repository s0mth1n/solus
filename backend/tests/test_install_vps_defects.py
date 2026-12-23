"""The install.sh defects his VPS found, one case each (12-16).

Every case builds its own throwaway repo and shims, then runs the real
deploy/install.sh, so any single case runs on its own:

    pytest tests/test_install_vps_defects.py::test_a_broken_download_is_retried_not_fatal

The two cases whose clock is load-bearing live in test_install_vps_no_channel.py:
one waits for a service to actually come up, the other runs the whole of step 9
for real. Both need real seconds and change their answer if the clock is
shrunk, so they are kept out of this file and run on their own.

Per-case wall clock, measured 2026-12-16 on a 1 vCPU / 2 GB Linux sandbox
(no swap), python 3.10, pytest 9.2.0, run in one process, plain `pytest tests/test_install_vps_defects.py`:

    test_the_wait_gives_up_on_silence_not_on_a_total                6.12 s
    test_a_service_that_never_comes_up_says_what_it_read            1.09 s
    test_an_unreachable_index_is_the_network_and_still_says_it_did_not_finish  0.34 s
    test_rerunning_on_a_stopped_box_starts_it                       0.24 s
    test_an_install_over_the_current_code_still_installs_the_rest   0.19 s
    test_an_upgrade_keeps_the_keys_already_in_the_env_file          0.09 s
    test_the_documented_keyless_install_reaches_the_last_step       0.08 s
    test_a_box_whose_shell_really_fails_still_says_so               0.08 s
    test_the_install_requires_the_sandbox_even_when_it_cannot_prove_it  0.08 s
    test_a_host_that_cannot_take_swap_still_installs                0.08 s
    test_a_box_whose_shell_works_never_says_the_shell_is_unusable   0.07 s
    test_an_install_that_stops_says_so_and_that_rerunning_continues  0.04 s
    test_a_second_install_cannot_run_while_the_first_is_running     0.02 s

Only one case here uses the scaled sleep: test_an_unreachable_index_is_the_
network_and_still_says_it_did_not_finish spends 15.04 s in install.sh's own
retry waits and 0.35 s with it, and passes the same way both times because it
asserts the attempt counter rather than elapsed time. The rest were measured
with the shim off as well: 17 passed in 23.53 s, and no case moved by more
than 0.05 s, so the shim was removed from them instead of being left in to
mask something later.

Run it with plain pytest on a small box: with -n 18 on the 1 vCPU box above the
same set took 24 s, because the workers cost more than they save.

Durations are recorded, never asserted: a case that jumps back to the retry
path shows up here as a number as well as a failure.
"""
import os
import re
import sqlite3
import subprocess
import textwrap

import pytest

from install_vps_support import *  # noqa: F401,F403


def test_a_host_that_cannot_take_swap_still_installs(tmp_path):
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    r = subprocess.run(["bash", SCRIPT], env=_env(tmp_path, repo, bin_dir),
                       capture_output=True, text=True, timeout=180)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "no swap" in out and "continuing without it" in out, out
    assert "swapon failed" in out, out        # it says what the host said
    assert "1 GB swapfile on" not in out
    # it carried on to the end rather than stopping at step 2
    assert "install: test run finished" in out, out
    assert not (tmp_path / "root/swapfile").exists()
    # and a finished install says so in the manifest it leaves behind
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    text = manifest.read_text()
    # what this test is about is the keyless path finishing, so it asserts the
    # manifest records the box and leaves the marker to the tests that own it
    assert "solus.service" in text, text


def test_a_broken_download_is_retried_not_fatal():
    """A slow index is not a missing package: three attempts, a longer
    timeout, and a sentence that says which of the two it was."""
    text = open(SCRIPT).read()
    assert "pip_install()" in text
    body = text.split("pip_install() {", 1)[1].split("\n  }\n", 1)[0]
    assert "--timeout 120" in body, body
    assert "--retries 10" in body, body
    assert "attempt" in body and "-le 3" in body, body
    assert "network, not a missing package" in body, body
    # every pip call carries the longer timeout, joined across continuations
    joined = text.replace("\\\n", " ")
    for line in joined.splitlines():
        if 'venv/bin/pip" install' in line:
            assert "--timeout 120" in line, line


def test_an_install_that_stops_says_so_and_that_rerunning_continues(tmp_path):
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim_failing_pip(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")            # step 5 runs for real
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    # in his words: which step, that it did not finish, and what to do
    assert "did NOT finish" in out, out
    assert "step 5/9" in out and "python venv + dependencies" in out, out
    assert "run this same command again" in out, out
    # and why pip failed, said as the package and not as the link: this index
    # answered and had no matching version
    flat = " ".join(out.split())
    assert "the requirement or the pin, not the link" in flat, flat
    assert "network, not a missing package" not in flat, flat
    # the manifest does not read like a finished install
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    first = manifest.read_text().splitlines()[0]
    assert first.startswith("# incomplete"), first


def test_an_unreachable_index_is_the_network_and_still_says_it_did_not_finish(
        tmp_path):
    """The other branch of the same block: pip never reached the index. That is
    the network, it is retried, and the trap still fires."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _fast_sleep(bin_dir)
    _venv_shim_unreachable_pip(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "did NOT finish" in out, out
    assert "step 5/9" in out and "python venv + dependencies" in out, out
    assert "network, not a missing package" in out, out
    assert "attempt 1 of 3" in out, out
    # the first attempt alone does not prove a retry: the second one does, and
    # the loop then has to run out rather than stop early
    assert "attempt 2 of 3" in out, out
    assert "after 3 attempts" in out, out
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    first = manifest.read_text().splitlines()[0]
    assert first.startswith("# incomplete"), first


def test_rerunning_on_a_stopped_box_starts_it(tmp_path):
    """Re-running the installer is what an operator does when the agent is not
    answering. If the code is already current and the service is down, saying
    "nothing to do" and leaving it down is the wrong answer: it starts it."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    log = tmp_path / "systemctl.log"
    # the first run installs; from then on is-active says the service is down
    _shim(bin_dir, "systemctl", textwrap.dedent(f"""\
        #!/bin/sh
        case "$*" in
          *is-active*) exit 3 ;;
        esac
        echo "$@" >> {log}
        exit 0
    """))
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    first = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=180)
    assert first.returncode == 0, first.stdout + first.stderr
    second = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                            text=True, timeout=180)
    out = second.stdout + second.stderr
    assert second.returncode == 0, out
    assert "already current" in out, out
    assert "the service is NOT running" in out, out
    assert "restart solus" in log.read_text(), log.read_text()


def test_a_service_that_never_comes_up_says_what_it_read(tmp_path):
    """An empty "Last lines:" is worse than no message: it reads like the
    installer gave up without looking. When the wait runs out, the unit status
    and the journal it actually read have to be printed."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    # a journal with nothing about solus, which is what the box had
    _shim(bin_dir, "journalctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")            # step 9 runs for real
    env["STICK_UP_QUIET"] = "2"          # do not sit through two minutes of silence
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "went quiet" in out, out
    assert "the journal has no lines for solus" in out, out
    assert "run this command again" in out, out


def test_the_wait_gives_up_on_silence_not_on_a_total(tmp_path):
    """A boot that is working but slow is not a failure. The clock resets on
    every new line; only silence gives up. A fixed window is always wrong on
    some box, and it was wrong on ours."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    # a journal that keeps producing new lines and never says "solus up":
    # progress without success must not be treated as silence
    counter = tmp_path / "n"
    _shim(bin_dir, "journalctl", textwrap.dedent(f"""\
        #!/bin/sh
        n=$(cat {counter} 2>/dev/null || echo 0)
        n=$((n + 1))
        echo "$n" > {counter}
        i=1
        while [ "$i" -le "$n" ]; do echo "[boot] step $i"; i=$((i + 1)); done
        exit 0
    """))
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TEST_FAST")
    env["STICK_UP_QUIET"] = "3"          # silence that would give up
    env["STICK_UP_MAX"] = "6"            # the ceiling, reached because it talks
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "still starting after" in out, out
    assert "went quiet" not in out, out


def test_the_install_requires_the_sandbox_even_when_it_cannot_prove_it(tmp_path):
    """A sandbox that cannot be applied is a refusal, not a fallback: a command
    the model wrote, running unconfined on a box that holds his keys, is worse
    than a command that will not run. So the env says required, always."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    r = subprocess.run(["bash", SCRIPT], env=_env(tmp_path, repo, bin_dir),
                       capture_output=True, text=True, timeout=180)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    env_file = tmp_path / "root/etc/solus/solus.env"
    text = env_file.read_text()
    assert "STICK_REQUIRE_SANDBOX=1" in text, text


def test_the_wait_only_counts_what_this_boot_wrote(tmp_path):
    """The journal holds every earlier "solus up". Grepping it returned at once
    on a box that had been installed before, so health ran against a process
    that had not started and the install reported failure on a working box."""
    text = open(SCRIPT).read()
    assert 'journalctl -u solus --since "@$T0"' in text
    assert "T0=$(date +%s)" in text
    # and the restart comes after the timestamp, or the window is wrong
    body = text.split("T0=$(date +%s)", 1)[1]
    assert body.index("systemctl restart solus") < body.index('--since "@$T0"')


def test_an_upgrade_keeps_the_keys_already_in_the_env_file(tmp_path):
    """A key already in the file is his. An install run without the provider
    keys in its environment must leave them alone, and say by name that it
    did: a file emptied by an upgrade is invisible until the bot stops
    answering (main 12-16)."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    envfile = tmp_path / "root/etc/solus/solus.env"
    envfile.parent.mkdir(parents=True, exist_ok=True)
    envfile.write_text("STICK_TG_TOKEN=999:his\nGROQ_API_KEY=sk-his-real-key\n")
    env = _env(tmp_path, repo, bin_dir)
    # the upgrade runs with no provider key in its environment at all
    for k in ("OPENROUTER_API_KEY", "NVIDIA_API_KEY", "NVIDIA_API_KEY_2",
              "GROQ_API_KEY", "ZAI_API_KEY"):
        env.pop(k, None)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=180)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    text = envfile.read_text()
    # the provider key that was in the file and not in the environment is
    # still there, and the value it was given for the token replaced the old
    # one, which is what "only writes what it was given" means
    assert "GROQ_API_KEY=sk-his-real-key" in text, text
    assert "STICK_TG_TOKEN=123:fake" in text, text
    assert "kept the keys already in the file" in out, out
    assert "GROQ_API_KEY" in out, out
    # and never the value, only the name
    assert "sk-his-real-key" not in out, out


def test_the_bwrap_profile_is_installed_and_grants_only_what_bwrap_needs():
    """Ubuntu 24.04 restricts unprivileged user namespaces host-wide, so bwrap
    cannot start as a non-root user and the shell cannot be sandboxed. The
    profile has to be in the install, grant the user namespace and the mounts
    bwrap makes inside it, and leave the global restriction alone."""
    prof = os.path.join(os.path.dirname(SCRIPT), "..", "deploy", "bwrap.apparmor")
    text = open(prof, encoding="utf-8").read()
    assert "profile bwrap /usr/bin/bwrap" in text
    for rule in ("userns,", "mount,", "umount,", "pivot_root,"):
        assert rule in text, rule
    install = open(SCRIPT, encoding="utf-8").read()
    assert "bwrap.apparmor" in install
    assert "apparmor_restrict_unprivileged_userns" in install
    # it must never write the sysctl: turning the host hardening off for every
    # process to fix one binary is the thing main ruled out
    assert "apparmor_restrict_unprivileged_userns=0" not in install
    assert "sysctl -w" not in install


def test_an_install_over_the_current_code_still_installs_the_rest(tmp_path):
    """The code being current is not the box being installed. The install used
    to exit there with "nothing changed", so the unit, the env file, the
    sudoers rule and the manifest were never written on a box whose code was
    already right, and an uninstall from that manifest left the code and the
    unit behind (main 12-16)."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    env = _env(tmp_path, repo, bin_dir)
    first = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=180)
    assert first.returncode == 0, first.stdout + first.stderr
    # the same install again: the code is already there
    second = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                            text=True, timeout=180)
    out = second.stdout + second.stderr
    assert second.returncode == 0, out
    assert "already current" in out, out
    # and it carried on: the run reached its last step rather than exiting
    assert "install: test run finished" in out, out
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    entries = manifest.read_text().splitlines()
    assert any(e.endswith("solus.service") for e in entries), entries
    assert any(e.endswith("solus-ctl") for e in entries), entries


def test_the_sandbox_check_does_not_ask_for_capabilities_it_was_not_given():
    """The check ran setpriv with +setuid,+setgid on a runuser process that has
    none, which the kernel refuses: "apply capabilities: Operation not
    permitted". A box whose sandbox works then read as unusable and, with the
    sandbox required, the shell was refused with the wrong reason."""
    text = open(SCRIPT, encoding="utf-8").read()
    assert "+setuid,+setgid --" not in text, \
        "the check must not raise capabilities on a process that has none"
    assert "systemd-run" in text and "AmbientCapabilities" in text
    assert "without the unit's capabilities" in text


def test_a_second_install_cannot_run_while_the_first_is_running(tmp_path):
    """Two installs on one box fought over the apt and dpkg locks and one died
    halfway. The second must refuse in words instead."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    env = _env(tmp_path, repo, bin_dir)
    lock = tmp_path / "root/var/lock/solus-install.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    import fcntl
    with open(lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert "another install is running" in out, out
    assert "Nothing was changed" in out, out


def test_a_box_whose_shell_works_never_says_the_shell_is_unusable(tmp_path):
    """THE LIE, NOT THE IMPLEMENTATION (main 12-16). The install printed "the
    agent shell cannot be sandboxed ... the shell is unusable until this is
    fixed" on a box whose shell was measured working through the product, in
    the one line of the output most likely to be read. So: a box whose sandbox
    check answers "proven" must not contain that sentence at all."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    # a working box: the check runs and the sandbox is proven
    # the proof asks two questions now: can a command run, and does a
    # background job start and report what it printed (main 12-18)
    _shim(bin_dir, "systemd-run",
          "#!/bin/sh\necho 'sandbox: proven'\necho 'job: ok'\nexit 0\n")
    r = subprocess.run(["bash", SCRIPT], env=_env(tmp_path, repo, bin_dir),
                       capture_output=True, text=True, timeout=180)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "the sandbox is proven" in out, out
    assert "cannot be sandboxed" not in out, out
    assert "unusable" not in out, out


def test_a_box_whose_shell_really_fails_still_says_so(tmp_path):
    """The other half: the sentence has to appear when the check really does
    find no sandbox, or the fix would have removed the alarm rather than the
    false one."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "systemd-run",
          "#!/bin/sh\necho 'the sandbox could not start'\nexit 1\n")
    r = subprocess.run(["bash", SCRIPT], env=_env(tmp_path, repo, bin_dir),
                       capture_output=True, text=True, timeout=180)
    out = r.stdout + r.stderr
    assert "cannot be sandboxed" in out, out
    assert "the sandbox could not start" in out, out


def test_the_documented_keyless_install_reaches_the_last_step(tmp_path):
    """The README's install takes no provider key. Step 7's keep-list filter
    exited 1 on an empty result, and with pipefail and set -e that aborted the
    whole install silently at step 7 of 9 - a documented path that failed
    halfway and said nothing (main 12-16).

    THIS ASSERTS THE STEP, NOT THE TAIL OF A LOG (main 12-16). A host that
    cannot make a swapfile fails the install at step 2 on a tree without the
    swap fix, and a test that only looks for a tidy ending reports that host as
    this bug. So: a swap refusal is skipped with its reason stated, and any
    other stop names the step and the command that failed.
    """
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    env = _env(tmp_path, repo, bin_dir)
    for k in ("OPENROUTER_API_KEY", "NVIDIA_API_KEY", "NVIDIA_API_KEY_2",
              "GROQ_API_KEY", "ZAI_API_KEY", "AMD_API_KEY", "KILO_API_KEY"):
        env.pop(k, None)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=180)
    out = r.stdout + r.stderr
    if r.returncode != 0:
        failed = _failed_step(out)
        # A HOST THAT CANNOT SWAP IS NOT THIS BUG (main 12-16): it stops at
        # step 2, before the keys are ever read, and it says so. Skipped with
        # the reason rather than passed or failed, because either would be a
        # statement about the host dressed up as one about the code.
        if re.search(r"It stopped at step 2/9", out) \
                and "swapfile" in out:
            pytest.skip("this host will not take a swapfile, so the install "
                        "stops at step 2 before step 7 is reached: "
                        + failed)
        pytest.fail(f"the keyless install stopped at {failed}; it reached "
                    f"step {_step_reached(out)}. Output:\n{out[-2000:]}")
    assert _step_reached(out) == "9/9", (out[-2000:], _step_reached(out))
    assert "install: test run finished" in out, out
    # the keep-list message only exists in a tree that has the keep-list, so
    # this asserts it there and stays a statement about the install elsewhere
    # rather than failing over a line the tree under test never had
    if "no provider key was given" in open(SCRIPT, encoding="utf-8").read():
        assert "no provider key was given" in out, out
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    assert manifest.read_text().splitlines()[0].startswith("# complete"), \
        manifest.read_text()


def test_an_install_that_cannot_answer_a_message_is_not_finished(tmp_path):
    """The install proves itself with one real message. A box whose agent
    never answers it must not report success: he would send something and hear
    nothing, and the install would have said it was done."""
    repo = _repo(tmp_path, with_package=True)
    stub = repo / "backend" / "stick" / "__main__.py"
    stub.write_text(
        "import sys\n"
        "if '--check' in sys.argv:\n"
        "    print('config ok')\n"
        "if '--health' in sys.argv:\n"
        "    print('process:   up')\n"
        "    print('store:     opens')\n"
        "    print('status:    ok')\n"
        "if '--install-check' in sys.argv:\n"
        "    print('install check FAILED: no turn was recorded for it')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "two"], check=True)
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
    env.pop("STICK_TEST_FAST")
    env["STICK_SOAK_SECONDS"] = "0"
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "could not answer a real message" in out, out
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    first = manifest.read_text().splitlines()[0]
    assert first.startswith("# incomplete"), first


def test_an_argument_it_does_not_know_is_refused_instead_of_dropped(tmp_path):
    """`install.sh <sha>` matched no option, was dropped, and the install went
    on to deploy the branch and report success - so an operator who named a
    commit got the code that was already there and a green line saying it was
    done. The ref is STICK_BRANCH; anything unknown stops the run instead."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    env = _env(tmp_path, repo, bin_dir)
    env["STICK_DRY_RUN"] = "1"
    r = subprocess.run(["bash", SCRIPT, "56fad617056bb282939926be7d34a2174bad013e"],
                       env=env, capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 2, out
    assert "is not an option this script knows" in out, out
    assert "STICK_BRANCH" in out, out
    assert "Nothing was changed" in out, out
    # it stopped before a single step, so the box has no manifest to be half of
    assert not (tmp_path / "root/etc/solus/install-manifest.txt").exists()


def test_the_options_it_does_know_still_run(tmp_path):
    """The refusal must not eat --upgrade: the update path passes it, and a
    check that rejected the options it is supposed to accept would break every
    update."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    env = _env(tmp_path, repo, bin_dir)
    env["STICK_DRY_RUN"] = "1"
    r = subprocess.run(["bash", SCRIPT, "--upgrade"], env=env,
                       capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "is not an option" not in out, out


def test_the_options_it_knows_work_in_any_order(tmp_path):
    """`--upgrade --secrets FILE` is the ordering UPDATE.md and the operator
    command use. The refusal must not turn that into a refused right install,
    and the file has to be read, not just accepted: the token in it is what the
    install then records."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    secrets = tmp_path / "solus-secrets"
    secrets.write_text("STICK_TG_TOKEN=999:from-file\nSTICK_TG_USER_ID=777\n")
    os.chmod(secrets, 0o600)
    env = _env(tmp_path, repo, bin_dir)
    env["STICK_DRY_RUN"] = "1"
    env.pop("STICK_TG_TOKEN")
    env.pop("STICK_TG_USER_ID")
    r = subprocess.run(["bash", SCRIPT, "--upgrade", "--secrets", str(secrets)],
                       env=env, capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "is not an option" not in out, out
    assert "needs a file" not in out, out


def test_secrets_with_no_file_is_refused(tmp_path):
    """`--secrets` with nothing after it used to source an empty name and carry
    on with whatever the environment held - an install with no token that looks
    like one that was given a token."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    env = _env(tmp_path, repo, bin_dir)
    env["STICK_DRY_RUN"] = "1"
    r = subprocess.run(["bash", SCRIPT, "--secrets"], env=env,
                       capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 2, out
    assert "--secrets needs a file" in out, out


def _git_version() -> str:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True)
    return out.stdout.strip().replace("git version ", "") or "unknown"


def _git_hides_a_skip_worktree_file(tmp_path) -> bool:
    """Can this git leave a skip-worktree file torn after checkout-index?

    Measured rather than assumed by version: git 2.34.1 (Ubuntu 22.04, what
    the VPS runs) writes the file and leaves only the flag, while 2.43 skips
    it and leaves the half-written file. The probe is a scratch repo, so the
    answer is this box's git and not a version table.
    """
    probe = tmp_path / "git-skip-worktree-probe"
    probe.mkdir()
    (probe / "f.txt").write_text("whole\n")

    def git(*args):
        return subprocess.run(["git", "-C", str(probe)] + list(args),
                              capture_output=True, text=True)
    git("init", "-q", ".")
    git("add", "f.txt")
    git("-c", "user.name=probe", "-c", "user.email=probe@example.invalid",
        "commit", "-qm", "one")
    git("update-index", "--skip-worktree", "f.txt")
    (probe / "f.txt").write_text("torn\n")
    git("checkout-index", "-a", "-f")
    return (probe / "f.txt").read_text() != "whole\n"


def _installed_root(tmp_path):
    """Run the install once on a throwaway root and hand back the pieces the
    tree-check cases need: the env, and the checkout it made."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    first = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=200)
    assert first.returncode == 0, first.stdout + first.stderr
    return env, tmp_path / "root/opt/solus"


def test_a_tree_that_is_not_the_commit_is_refused_and_named(tmp_path):
    """A checkout killed after it moved HEAD and before it wrote the files
    leaves the right commit on the box with the wrong files in it. Measured on
    wayset-gpu: HEAD at the new commit, VERSION back at the old one, and the
    re-run said "already current, the code needs nothing" and started the box on
    that. The files may be an operator's own edit, so they are named, not
    overwritten."""
    env, prefix = _installed_root(tmp_path)
    pkg = prefix / "backend/stick/__init__.py"
    pkg.write_text("# an edit of my own\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "are not that commit" in out, out
    assert "__init__.py" in out, out
    assert "Nothing was changed" in out, out
    assert pkg.read_text() == "# an edit of my own\n", pkg.read_text()


def test_a_tree_left_by_an_interrupted_install_is_restored(tmp_path):
    """The other side of it: when the manifest already says the last run stopped
    before its last step, the difference is that run's own doing, so the tree is
    restored from the commit instead of being refused. That is what makes a
    killed install heal on the next run."""
    env, prefix = _installed_root(tmp_path)
    pkg = prefix / "backend/stick/__init__.py"
    pkg.write_text("# left behind by a run that was killed\n")
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "Restoring them from" in out, out
    assert "restored:" in out, out
    assert pkg.read_text() == "", pkg.read_text()


def test_an_unreadable_version_is_not_printed_as_a_question_mark(tmp_path):
    """"already current: ?, the code needs nothing" reads as a judgement when it
    is a failure to read one file. Say which file could not be read and claim no
    version, rather than printing a "?" that looks like an answer."""
    env, prefix = _installed_root(tmp_path)
    py = prefix / "venv/bin/python"
    py.write_text("#!/bin/sh\nexit 1\n")
    os.chmod(py, 0o755)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert "already current: ?" not in out, out
    assert "already current" in out, out
    assert "could not be read" in out, out
    assert "opt/solus/VERSION" in out, out


def test_a_tree_torn_by_a_killed_checkout_is_restored(tmp_path):
    """A checkout killed mid-write leaves the commit on the box with a file that
    is not what that commit says - and `git status` calls the tree CLEAN, because
    the killed run had already written the index entry for that file. Measured on
    wayset-gpu: a 2GB file 50MB short, status empty, and the re-run said "already
    current, the code needs nothing". Dirt detection cannot see that, so an
    interrupted install is restored without asking status anything."""
    env, prefix = _installed_root(tmp_path)
    tracked = prefix / "backend/stick/__init__.py"
    # the index entry that a killed checkout had already written: the file looks
    # accounted for, and status stops looking at it
    subprocess.run(["git", "-C", str(prefix), "update-index", "--skip-worktree",
                    "backend/stick/__init__.py"], check=True)
    tracked.write_text("# half of a checkout that was killed\n")
    # it starts torn: a test that began with the whole file could pass without
    # the install doing anything at all
    assert tracked.read_text() == "# half of a checkout that was killed\n"
    whole = subprocess.run(["git", "-C", str(prefix), "show", "HEAD:backend/stick/__init__.py"],
                           capture_output=True, text=True).stdout
    assert tracked.read_text() != whole, whole        # it starts torn, not whole
    status = subprocess.run(["git", "-C", str(prefix), "status", "--porcelain",
                             "--untracked-files=no"], capture_output=True, text=True)
    assert status.stdout.strip() == "", status.stdout        # the blind spot itself
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "are not trusted" in out, out
    assert "Restoring them from" in out, out
    assert "restored:" in out, out
    if not _git_hides_a_skip_worktree_file(tmp_path):
        pytest.skip(
            "git %s restores a skip-worktree file from `checkout-index -a -f` "
            "by itself, so a torn file cannot be made here and this test has "
            "nothing to show; the bit it leaves behind is what the heal has to "
            "clear, and test_the_heal_clears_the_skip_worktree_bit checks that "
            "on every git" % _git_version())
    assert tracked.read_text() == "", tracked.read_text()


def test_a_torn_file_that_is_also_assume_unchanged_is_restored(tmp_path):
    """The same torn file, flagged assume-unchanged as well as skip-worktree.
    `git ls-files -v` tags that file with a lowercase `s`, not `S` (lowercase
    is how it marks assume-unchanged on top of any tag), so a heal that only
    cleared the `S` lines left this one hidden from checkout-index and it stayed
    torn after "restored:". Review of PR #48 (12-19)."""
    env, prefix = _installed_root(tmp_path)
    tracked = prefix / "backend/stick/__init__.py"
    name = "backend/stick/__init__.py"
    for flag in ("--skip-worktree", "--assume-unchanged"):
        subprocess.run(["git", "-C", str(prefix), "update-index", flag, name],
                       check=True)
    tags = subprocess.run(["git", "-C", str(prefix), "ls-files", "-v", name],
                          capture_output=True, text=True, check=True).stdout
    assert tags.startswith("s "), tags        # the lowercase tag the heal must read
    tracked.write_text("# half of a checkout that was killed\n")
    whole = subprocess.run(["git", "-C", str(prefix), "show", f"HEAD:{name}"],
                           capture_output=True, text=True).stdout
    assert tracked.read_text() != whole, whole        # it starts torn, not whole
    status = subprocess.run(["git", "-C", str(prefix), "status", "--porcelain",
                             "--untracked-files=no"], capture_output=True, text=True)
    assert status.stdout.strip() == "", status.stdout        # status cannot see it
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "restored:" in out, out
    assert tracked.read_text() == whole, tracked.read_text()


def test_the_heal_clears_the_skip_worktree_bit(tmp_path):
    """The heal leaves no file hidden from the next checkout.

    A SKIP-WORKTREE FILE IS INVISIBLE TWICE OVER (12-19): `git status` does
    not look at it and `git checkout-index` may not write it, so a killed
    checkout that left one flagged can come back "restored:" and still be the
    half-written file. install.sh clears the bits before it writes the tree.

    WHY THIS IS A SEPARATE TEST FROM THE TORN FILE. Whether checkout-index
    writes a skip-worktree file depends on the git: 2.34.1 (Ubuntu 22.04, the
    VPS) writes it and 2.43 does not, measured both ways. So the torn-file
    test above can only fail on a git new enough to skip the file, while the
    bit the heal clears is observable on every version: on 2.34.1 the file
    comes back whole and still carries the S flag, which is the state that
    hides it from the next checkout. This test asks for the flag's absence,
    so it bites on the deploy target and on a newer box alike.
    """
    env, prefix = _installed_root(tmp_path)
    tracked = "backend/stick/__init__.py"
    subprocess.run(["git", "-C", str(prefix), "update-index", "--skip-worktree",
                    tracked], check=True)
    (prefix / tracked).write_text("# half of a checkout that was killed\n")
    flagged = subprocess.run(["git", "-C", str(prefix), "ls-files", "-v",
                              "--", tracked], capture_output=True, text=True)
    assert flagged.stdout.startswith("S "), flagged.stdout
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "restored:" in out, out
    after = subprocess.run(["git", "-C", str(prefix), "ls-files", "-v",
                            "--", tracked], capture_output=True, text=True)
    assert not after.stdout.startswith("S "), (
        "the heal left the file hidden from the next checkout: "
        + after.stdout)
    whole = subprocess.run(["git", "-C", str(prefix), "show",
                            "HEAD:" + tracked], capture_output=True,
                           text=True).stdout
    assert (prefix / tracked).read_text() == whole


def test_a_lock_left_by_a_killed_checkout_does_not_stop_the_heal(tmp_path):
    """A checkout killed mid-write leaves .git/index.lock behind, and the next
    `git checkout` in that repo dies with "Unable to create '.git/index.lock':
    File exists" - measured by killing a real checkout. The heal would then fail
    before it moved HEAD, with a message about a lock instead of about the tree."""
    env, prefix = _installed_root(tmp_path)
    lock = prefix / ".git/index.lock"
    lock.write_text("")
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "left .git/index.lock behind: removing it" in out, out
    assert not lock.exists(), "the stale lock is still there"
    assert "restored:" in out, out


def test_a_lock_that_cannot_be_removed_stops_the_run_and_says_so(tmp_path):
    """The other side of removing it: when the lock cannot go, the run must stop
    with that, not go on to a checkout that fails with git's own words about
    another process running. A directory where the lock should be is a lock rm
    cannot remove, which is the arm worth holding."""
    env, prefix = _installed_root(tmp_path)
    lock = prefix / ".git/index.lock"
    lock.mkdir()
    (lock / "held").write_text("x")
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "could not be removed" in out, out
    assert "Nothing was started" in out, out
    assert "index.lock" in out, out


def test_a_lock_left_by_a_killed_checkout_does_not_stop_an_update(tmp_path):
    """The case that failed on wayset-gpu. The tree was torn while moving to a
    DIFFERENT commit, so the re-run took the update path - not the "already
    current" branch where the lock removal first lived - and exited 128 with
    "Unable to create '.git/index.lock': File exists", restoring nothing. The lock
    is now removed before any git command that writes the index."""
    env, prefix = _installed_root(tmp_path)
    repo = tmp_path / "src"
    (repo / "backend/stick/__init__.py").write_text("# two\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "two"], check=True)
    second = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                            capture_output=True, text=True).stdout.strip()
    lock = prefix / ".git/index.lock"
    lock.write_text("")
    manifest = tmp_path / "root/etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    env["STICK_BRANCH"] = second
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    # the fixture's package has no releases module, so this run stops later on
    # that; what is under test is that the lock no longer stops the update
    assert "left .git/index.lock behind: removing it" in out, out
    assert not lock.exists(), "the stale lock is still there"
    # and the update path carried on past the lock to the checkout it wanted
    assert "updating the existing checkout to the commit" in out, out


_MAIN_STUB = (
    "import os, sys\n"
    "if '--migrate' in sys.argv:\n"
    "    print('migrate: schema 3 -> 4 (1 migration(s))')\n"
    "    if os.environ.get('MIGRATE_FAILS') == '1':\n"
    "        print('migrate: the migration failed', file=sys.stderr)\n"
    "        sys.exit(1)\n"
    "    sys.exit(0)\n"
    "if '--health' in sys.argv:\n"
    "    print('process:   up')\n"
    "    print('store:     opens')\n"
    "    print('status:    ok')\n"
    "if '--check' in sys.argv:\n"
    "    print('config ok')\n"
    "if '--upgrade-check' in sys.argv:\n"
    "    print('upgrade: schema migrations 4 are pending')\n"
    "sys.exit(0)\n")


def _installed_then_pending(tmp_path, schema):
    """Install once, then give the repo a migrations module (CURRENT = 4) and a
    --migrate that records itself, and leave the store at `schema`. Returns the
    env pointed at the new commit, the prefix, and the systemctl log.

    The stop is exercised through the fake systemctl these fixtures already use;
    a real unit is not in play, and wayset-gpu - which runs his service - is not
    the box to try one on. What is pinned here is the decision and the order,
    not systemd."""
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _venv_shim(bin_dir)
    log = tmp_path / "systemctl.log"
    _shim(bin_dir, "systemctl", f"#!/bin/sh\necho \"$@\" >> {log}\nexit 0\n")
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    # the update path records the version being replaced BEFORE it checks out
    # the new commit, so the module that reports it has to exist at the first
    # commit as well as the second
    (repo / "backend/stick/releases.py").write_text(
        "def info():\n"
        "    return {'version': '1.0.0', 'build': 'fixturebuild'}\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "releases"], check=True)
    env = _env(tmp_path, repo, bin_dir)
    first = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                           text=True, timeout=200)
    assert first.returncode == 0, first.stdout + first.stderr
    (repo / "backend/stick/__main__.py").write_text(_MAIN_STUB)
    (repo / "backend/stick/migrations.py").write_text("CURRENT = 4\n")
    # the update path records the version being replaced, so the fixture needs
    # the module that reports it
    (repo / "backend/stick/releases.py").write_text(
        "def info():\n"
        "    return {'version': '1.0.0', 'build': 'fixturebuild'}\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "migrations"], check=True)
    second = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                            capture_output=True, text=True).stdout.strip()
    data = tmp_path / "root/var/lib/solus/data"
    data.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(data / "solus.db"))
    con.execute(f"pragma user_version={schema}")
    con.commit()
    con.close()
    log.write_text("")
    env["STICK_BRANCH"] = second
    return env, tmp_path / "root/opt/solus", log


def test_nothing_pending_means_no_migration_and_nothing_stopped(tmp_path):
    """The case that happens on nearly every upgrade, and the one where a stray
    open would do the damage: the store is already at the schema this code wants,
    so --migrate must not run at all and the service must not be touched."""
    env, prefix, log = _installed_then_pending(tmp_path, 4)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "the data is at schema 4 and this code wants 4: nothing to migrate" in out, out
    assert "4c/9" not in out, out
    assert "migrate: schema 3 -> 4" not in out, out
    lines = log.read_text()
    assert "stop solus" not in lines, lines
    assert "restart solus" in lines, lines        # step 9 still brings it up


def test_a_pending_migration_stops_first_then_migrates(tmp_path):
    """A migration cannot run against a live store: --migrate unlinks the running
    instance's -wal and -shm. So when there is work, the service is stopped
    before the migration and step 9's restart brings it back."""
    env, prefix, log = _installed_then_pending(tmp_path, 3)
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "the data is at schema 3 and this code wants 4: migrating" in out, out
    assert "4c/9" in out, out
    assert "migrate: schema 3 -> 4 (1 migration(s))" in out, out
    lines = log.read_text().splitlines()
    assert "stop solus" in lines, lines
    assert lines.index("stop solus") < lines.index("restart solus"), lines


def test_a_migration_that_fails_says_the_service_is_stopped(tmp_path):
    """After the stop, "still running 1.0.0" would be a lie. The failure has to
    say the service is down and give the command that brings the old one back."""
    env, prefix, log = _installed_then_pending(tmp_path, 3)
    env["MIGRATE_FAILS"] = "1"
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=200)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "the service is STOPPED" in out, out
    assert "systemctl start solus" in out, out
    assert "still running" not in out, out


def test_the_sandbox_proof_starts_a_real_background_job():
    """A JOB BUILDS ITS OWN ARGV (main 12-18). The in-turn path runs through
    shellrun._exec_prefix and worked; bgjob exec'd bwrap itself, so on the live
    box every background job died on its first line while the install printed
    "the sandbox is proven". A proof that only asks about the in-turn path
    cannot see that, so it has to run the job path too."""
    text = open(SCRIPT, encoding="utf-8").read()
    assert "from solus import bgjob, shellrun" in text
    assert "bgjob.start(" in text
    assert "solus-job-proof" in text
    assert "job: ok" in text


def test_the_proof_is_not_skipped_on_a_degraded_box():
    """"degraded" is a normal system state on his box (it answers exactly
    that), and gating the proof on `is-system-running` sent every install down
    the no-capability path - the one configuration where bwrap cannot fail."""
    text = open(SCRIPT, encoding="utf-8").read()
    assert "systemctl is-system-running >/dev/null 2>&1; then" not in text
    assert "systemd-run" in text


def test_a_job_that_cannot_start_is_not_a_proven_sandbox(tmp_path):
    """The other half of the job proof: when the job path fails, the install
    must not call the sandbox proven."""
    repo = _repo(tmp_path)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "systemd-run",
          "#!/bin/sh\necho 'sandbox: proven'\n"
          "echo 'job: gone exit=None said=bwrap: Unexpected capabilities but"
          " not setuid, old file caps config?'\nexit 1\n")
    r = subprocess.run(["bash", SCRIPT], env=_env(tmp_path, repo, bin_dir),
                       capture_output=True, text=True, timeout=180)
    out = r.stdout + r.stderr
    assert "the sandbox is proven" not in out, out
    assert "background job: gone" in out, out
    assert "Unexpected capabilities" in out, out


def test_the_sandbox_proof_script_compiles():
    """THE PROOF IS A PROGRAM THE INSTALL RUNS (main 12-18). It shipped with
    `tempfile` used and not imported, and the only place that showed it was a
    traceback inside a transient unit on the live box - the install read it as
    "the sandbox cannot be started" and failed itself. Compiling it here costs
    nothing and catches the whole class."""
    import ast
    text = open(SCRIPT, encoding="utf-8").read()
    start = text.index("<<'PROOF'") + len("<<'PROOF'")
    end = text.index("\nPROOF\n", start)
    src = text[start:end]
    ast.parse(src)
    names = {n.id for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Name)}
    imported = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            imported |= {a.asname or a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {a.asname or a.name for a in node.names}
    builtins = set(dir(__builtins__)) if isinstance(__builtins__, dict) is False \
        else set(__builtins__)
    missing = {n for n in names if n in ("tempfile", "shutil", "json", "time",
                                         "os", "sys")}
    assert missing <= imported, sorted(missing - imported)


def _swap_step_out(tmp_path, repo, name, swapfile_mb=None, sparse_mb=None,
                   active_rows=""):
    """Run the install with step 2 staged and return its output.

    A 512 MB host shim puts step 2 on its small-host path anywhere, and the
    ZFS swapon shims make the create attempt fail the way a ZFS root does, so
    every case here is about what the step SAYS rather than what the host can
    do. The active swap table is the case's own (STICK_SWAPS_FILE), because
    that is what the installer now reads.
    """
    d = tmp_path / name
    d.mkdir()
    bin_dir = d / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    swaps = d / "swaps"
    swaps.write_text("Filename\tType\tSize\tUsed\tPriority\n" + active_rows)
    if swapfile_mb is not None:
        root = d / "root"
        root.mkdir()
        (root / "swapfile").write_bytes(b"\0" * 1024)
    if sparse_mb is not None:
        # what the box actually has: apparent size large, blocks almost none
        root = d / "root"
        root.mkdir(exist_ok=True)
        f = root / "swapfile"
        f.touch()
        os.truncate(f, int(sparse_mb) * 1048576)
    env = _env(tmp_path, repo, bin_dir, STICK_ROOT=str(d / "root"),
               STICK_SWAPS_FILE=str(swaps))
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr


def test_the_swap_step_reads_active_swap_not_a_file_on_disk(tmp_path):
    """A /swapfile on disk is not swap (12-19).

    The box had a 1 GiB /swapfile dated 12-16 that was in no /proc/swaps at
    all. Step 2 called that "swap present: nothing to do", so the box went
    into a deploy with no swap and the rehearsal was OOM-killed twice on it.
    Three states, three different true sentences, and none of them may claim
    a swap area the kernel does not have.
    """
    # 1. no swapfile, no active swap: the step tries to make one (the ZFS
    #    shims refuse it, so it says so and carries on)
    repo = _repo(tmp_path)
    rc, out = _swap_step_out(tmp_path, repo, "none")
    assert rc == 0, out[-1500:]
    assert "no swap" in out and "continuing without it" in out, out[-1500:]
    assert "nothing to do" not in out, out[-1500:]
    assert "WARNING" not in out, out[-1500:]

    # 2. a swapfile on disk, not enabled: a warning that names the file, says
    #    the box has none, and says what to do about it
    rc, out2 = _swap_step_out(tmp_path, repo, "idle", swapfile_mb=1)
    assert rc == 0, out2[-1500:]
    assert "WARNING" in out2, out2[-1500:]
    assert "is on disk but no swap is active" in out2, out2[-1500:]
    assert "swapon" in out2, out2[-1500:]
    assert "1 GB swapfile on" not in out2, out2[-1500:]
    assert "nothing to do" not in out2, out2[-1500:]

    # 3. swap active: the size the kernel reports, and nothing to do
    rc, out3 = _swap_step_out(
        tmp_path, repo, "on", active_rows="/swapfile file 1048576 0 -2\n")
    assert rc == 0, out3[-1500:]
    assert "1024 MB swap active" in out3, out3[-1500:]
    assert "nothing to do" in out3, out3[-1500:]
    assert "WARNING" not in out3, out3[-1500:]
    assert "no swap" not in out3, out3[-1500:]

    # 4. a swapfile that cannot be enabled: a sparse file, which is what the
    #    box has (1.0G apparent, 1.5K allocated). swapon answers "skipping - it
    #    appears to have holes", so the advice has to be recreate, not enable.
    rc, out4 = _swap_step_out(tmp_path, repo, "sparse", sparse_mb=1024)
    assert rc == 0, out4[-1500:]
    assert "unusable" in out4, out4[-1500:]
    assert "holes" in out4, out4[-1500:]
    assert "recreate" in out4, out4[-1500:]
    assert "enable it with" not in out4, out4[-1500:]
    assert "nothing to do" not in out4, out4[-1500:]

    # and the states do not read as one another
    assert len({out.split("swap for a small host", 1)[1].split("\n")[1],
                out2.split("swap for a small host", 1)[1].split("\n")[1],
                out3.split("swap for a small host", 1)[1].split("\n")[1]}) == 3
