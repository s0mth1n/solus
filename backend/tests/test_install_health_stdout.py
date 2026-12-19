"""A closed log pipe is not an install-health result.

The report can be large enough to outlive the reader. Close stdout only after
its first health line reaches the reader, so this exercises the installer at
the health report rather than failing earlier in setup.
"""
import fcntl
import os
import subprocess

from install_vps_support import (
    SCRIPT, _env, _repo, _shim, _small_host_shim, _venv_shim,
    _zfs_swap_shims,
)

HEALTH_MARKER = b"process:   up\n"
HEALTH_PADDING = 8_000_000


def _install_with_stdout_closed_at_health(tmp_path, health):
    repo = _repo(tmp_path, with_package=True)
    stub = repo / "backend" / "solus" / "__main__.py"
    stub.write_text(
        "import sys\n"
        "if '--check' in sys.argv:\n"
        "    print('config ok')\n"
        "if '--health' in sys.argv:\n"
        "    print('process:   up')\n"
        "    print('store:     opens')\n"
        f"    print('status:    {health}')\n"
        + ("    print('problem:   store could not open')\n"
           if health == "FAILED" else "")
        + f"    print('padding: ' + 'x' * {HEALTH_PADDING})\n"
        + ("    sys.exit(1)\n" if health == "FAILED" else "")
        + "if len(sys.argv) > 1 and sys.argv[1].endswith('.yaml'):\n"
        "    print('solus up')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "large health"],
                   check=True)

    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _venv_shim(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "journalctl", '#!/bin/sh\necho "solus up"\nexit 0\n')
    _shim(bin_dir, "systemd-run", "#!/bin/sh\n"
          "echo 'sandbox: proven'\necho 'job: ok'\nexit 0\n")
    # `grep -q` can stop reading early and create an unrelated pipefail when
    # checking this intentionally oversized health fixture. Preserve its result
    # while consuming all input, so the only closed pipe is installer stdout.
    real_grep = subprocess.run(["sh", "-c", "command -v grep"],
                               capture_output=True, text=True,
                               check=True).stdout.strip()
    _shim(bin_dir, "grep", f'''#!/bin/bash
args=()
quiet=0
for arg in "$@"; do
  if [ "$arg" = "-q" ]; then quiet=1; else args+=("$arg"); fi
done
if [ "$quiet" = 1 ]; then exec {real_grep} "${{args[@]}}" >/dev/null; fi
exec {real_grep} "$@"
''')
    _shim(bin_dir, "runuser", "#!/bin/sh\n"
          'while [ "$1" != "--" ]; do shift; done\n'
          'shift\n'
          'exec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    env.pop("SOLUS_TEST_FAST", None)
    env["SOLUS_SOAK_SECONDS"] = "0"

    stderr_path = tmp_path / "installer.stderr"
    with stderr_path.open("wb") as stderr_file:
        proc = subprocess.Popen(["bash", SCRIPT], env=env,
                                stdout=subprocess.PIPE, stderr=stderr_file,
                                bufsize=0)
    try:
        # Keep the write small enough to guarantee the producer is still
        # emitting the health report after its first line reaches this reader.
        try:
            fcntl.fcntl(proc.stdout.fileno(), fcntl.F_SETPIPE_SZ, 4096)
        except OSError:
            pass
        tail = b""
        observed = bytearray()
        saw_health = False
        while True:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            observed.extend(chunk)
            if len(observed) > 4096:
                del observed[:-4096]
            combined = tail + chunk
            if HEALTH_MARKER in combined:
                saw_health = True
                proc.stdout.close()
                break
            tail = combined[-len(HEALTH_MARKER):]
        returncode = proc.wait(timeout=30)
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
        observed_text = bytes(observed).decode("utf-8", errors="replace")
        return returncode, stderr, saw_health, observed_text
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if proc.stdout and not proc.stdout.closed:
            proc.stdout.close()
        if proc.stderr and not proc.stderr.closed:
            proc.stderr.close()


def test_closed_stdout_during_healthy_health_report_does_not_fail_install(tmp_path):
    returncode, stderr, saw_health, stdout = _install_with_stdout_closed_at_health(
        tmp_path, "ok")
    assert saw_health, f"exit={returncode}; stderr={stderr}; stdout={stdout}"
    assert returncode == 0, f"healthy install exited {returncode}:\n{stderr}"
    assert "write error: Broken pipe" not in stderr, stderr


def test_closed_stdout_during_failed_health_report_still_names_health_failure(
        tmp_path):
    returncode, stderr, saw_health, stdout = _install_with_stdout_closed_at_health(
        tmp_path, "FAILED")
    assert saw_health, f"exit={returncode}; stderr={stderr}; stdout={stdout}"
    assert returncode == 1, stderr
    assert "install: the agent started and then reported itself broken" \
        in stderr, stderr
    assert "store could not open" in stderr, stderr
    assert "write error: Broken pipe" not in stderr, stderr
