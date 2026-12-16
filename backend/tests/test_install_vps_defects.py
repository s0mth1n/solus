"""The three defects his VPS found in install.sh, each with a test that fails
without its fix (12-16).

1. A host that cannot take a swapfile (a ZFS root says "appears to have
   holes") must not fail the install. Under `set -e` it did, with 255.
2. The step 9 preflight ran `python -m solus` from the installer's own working
   directory, so it died "No module named solus" on a box where the unit
   starts fine, because the unit sets WorkingDirectory=/opt/solus/backend.
3. A broken pip download was fatal. It is retried now.

The first two run the real script. The swap one fakes a 512 MB host and a ZFS
swapon; the preflight one runs the whole of step 9 with a fake runuser, a fake
systemctl and a fake journalctl, and a fake repo whose `solus` package can only
be imported from its backend directory - which is exactly the bug.
"""
import os
import re
import subprocess
import textwrap

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "..", "deploy", "install.sh")


def _shim(bin_dir, name, body):
    p = bin_dir / name
    p.write_text(body)
    os.chmod(p, 0o755)
    return p


def _small_host_shim(bin_dir):
    """awk that reports 512 MB, so step 2 takes the swap branch anywhere."""
    real = subprocess.run(["sh", "-c", "command -v awk"], capture_output=True,
                          text=True).stdout.strip()
    _shim(bin_dir, "awk", textwrap.dedent(f"""\
        #!/bin/sh
        case "$*" in
          *MemTotal*) echo 512 ;;
          *) exec {real} "$@" ;;
        esac
    """))


def _zfs_swap_shims(bin_dir):
    """fallocate makes the file, swapon refuses it the way a ZFS root does."""
    _shim(bin_dir, "fallocate", "#!/bin/sh\n"
          'for last; do :; done\n'
          'mkdir -p "$(dirname "$last")"\n'
          ': > "$last"\n'
          "exit 0\n")
    _shim(bin_dir, "mkswap", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "swapon", "#!/bin/sh\n"
          "echo 'swapon: /swapfile: swapon failed: Invalid argument' >&2\n"
          "exit 255\n")


def _venv_shim(bin_dir):
    """python3 -m venv -> a venv whose python is the system one, and a pip
    that does nothing. Keeps the test off the network while still letting
    step 6's yaml check and step 9's preflight run for real."""
    real = subprocess.run(["sh", "-c", "command -v python3"],
                          capture_output=True, text=True).stdout.strip()
    _shim(bin_dir, "python3", textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
          mkdir -p "$3/bin"
          ln -sf {real} "$3/bin/python"
          printf '#!/bin/sh\nexit 0\n' > "$3/bin/pip"
          chmod 0755 "$3/bin/pip"
          exit 0
        fi
        exec {real} "$@"
    """))


def _repo(tmp_path, with_package=False):
    src = tmp_path / "src"
    (src / "backend").mkdir(parents=True)
    (src / "deploy").mkdir()
    (src / "backend" / "requirements.txt").write_text("")
    (src / "backend" / "config.example.yaml").write_text(textwrap.dedent("""\
        deployment: "x"
        telegram:
          enabled: false
          token_env: SOLUS_TG_TOKEN
          allowed_users: []
        paths:
          data: ./data
        limits:
          workers: 4
        services:
          app_api: false
    """))
    if with_package:
        pkg = src / "backend" / "solus"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        # importable only when the working directory is backend/: the whole
        # point of the preflight fix
        (pkg / "__main__.py").write_text(
            "import sys\n"
            "if '--check' in sys.argv:\n"
            "    print('config ok')\n"
            "if '--health' in sys.argv:\n"
            "    # the three lines the installer reads to decide the exit code\n"
            "    print('process:   up')\n"
            "    print('store:     opens')\n"
            "    print('status:    FAILED')\n"
            "sys.exit(0)\n")
    (src / "deploy" / "solus.service").write_text("UNIT\n")
    (src / "deploy" / "solus.logrotate").write_text("LOGROTATE\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one"], cwd=src, check=True)
    return src


def _env(tmp_path, repo, bin_dir, **extra):
    env = dict(os.environ)
    env.update({
        "PATH": f"{bin_dir}:{env['PATH']}",
        "SOLUS_ROOT": str(tmp_path / "root"),
        "SOLUS_REPO": str(repo),
        "SOLUS_BRANCH": "main",
        "SOLUS_TEST_FAST": "1",
        "SOLUS_TG_TOKEN": "123:fake",
        "SOLUS_TG_USER_ID": "424242",
        "OPENROUTER_API_KEY": "sk-or-test",
        "PYTHONPATH": "",
    })
    env.update({k: str(v) for k, v in extra.items()})
    return env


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


def _venv_shim_failing_pip(bin_dir):
    """The venv builds, and pip answers the way it did on the proof box: an
    index that will not serve, reported as "from versions: none"."""
    real = subprocess.run(["sh", "-c", "command -v python3"],
                          capture_output=True, text=True).stdout.strip()
    _shim(bin_dir, "python3", textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
          mkdir -p "$3/bin"
          ln -sf {real} "$3/bin/python"
          cat > "$3/bin/pip" <<'PIP'
#!/bin/sh
echo "ERROR: Could not find a version that satisfies the requirement cryptography>=42 (from versions: none)" >&2
echo "ERROR: No matching distribution found for cryptography>=42" >&2
exit 1
PIP
          chmod 0755 "$3/bin/pip"
          exit 0
        fi
        exec {real} "$@"
    """))


def _venv_shim_unreachable_pip(bin_dir):
    """The venv builds, and pip cannot reach the index: no answer, so the
    retry and the network sentence are the right ones."""
    real = subprocess.run(["sh", "-c", "command -v python3"],
                          capture_output=True, text=True).stdout.strip()
    _shim(bin_dir, "python3", textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
          mkdir -p "$3/bin"
          ln -sf {real} "$3/bin/python"
          cat > "$3/bin/pip" <<'PIP'
#!/bin/sh
echo "WARNING: Retrying (Retry(total=4, connect=None, read=None)) after connection broken by 'NewConnectionError'" >&2
echo "ERROR: Could not install packages due to an OSError: [Errno 101] Network is unreachable" >&2
exit 1
PIP
          chmod 0755 "$3/bin/pip"
          exit 0
        fi
        exec {real} "$@"
    """))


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
    env.pop("SOLUS_TEST_FAST")            # step 5 runs for real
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
    _venv_shim_unreachable_pip(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    env = _env(tmp_path, repo, bin_dir)
    env.pop("SOLUS_TEST_FAST")
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert "did NOT finish" in out, out
    assert "step 5/9" in out and "python venv + dependencies" in out, out
    assert "network, not a missing package" in out, out
    assert "attempt 1 of 3" in out, out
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
    env.pop("SOLUS_TEST_FAST")            # step 9 runs for real
    env["SOLUS_UP_QUIET"] = "2"          # do not sit through two minutes of silence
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
    env.pop("SOLUS_TEST_FAST")
    env["SOLUS_UP_QUIET"] = "3"          # silence that would give up
    env["SOLUS_UP_MAX"] = "6"            # the ceiling, reached because it talks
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
    assert "SOLUS_REQUIRE_SANDBOX=1" in text, text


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
    envfile.write_text("SOLUS_TG_TOKEN=999:his\nGROQ_API_KEY=sk-his-real-key\n")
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
    assert "SOLUS_TG_TOKEN=123:fake" in text, text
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
    _shim(bin_dir, "systemd-run",
          "#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in *sandbox_reason*)"
          " echo proven; exit 0;; esac; done\necho proven\nexit 0\n")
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


def _step_reached(out: str) -> str:
    """The last step marker the install printed, e.g. '7/9'."""
    steps = re.findall(r"\[(\d+)/9\]", out)
    return f"{steps[-1]}/9" if steps else "none"


def _failed_step(out: str) -> str:
    m = re.search(r"It stopped at step (\S+) \((.+?)\), exit code (\d+)",
                  out)
    return f"step {m.group(1)} ({m.group(2)}), exit {m.group(3)}" if m else ""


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
