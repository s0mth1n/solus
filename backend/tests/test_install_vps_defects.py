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


def test_a_broken_download_is_retried_not_fatal():
    text = open(SCRIPT).read()
    installs = [ln for ln in text.splitlines() if 'venv/bin/pip" install' in ln]
    assert installs, "no pip install lines found"
    for line in installs:
        assert "--retries 10" in line and "--timeout 60" in line, line
