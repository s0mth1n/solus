"""Shared fixtures for the install.sh defect tests.

Everything here builds a throwaway repo and a bin directory of shims, then runs
the real deploy/install.sh as a subprocess. Nothing here is collected as a test.
"""
import http.server
import json
import os
import re
import subprocess
import textwrap
import threading

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "..", "deploy", "install.sh")


def _fast_sleep(bin_dir, divisor=50):
    """A sleep that lets time pass 50x faster instead of not at all.

    install.sh waits with sleep between polls, so a case that runs the script
    for real spends its minutes there. Scaling the argument keeps every wait in
    order and keeps their relative lengths, so a loop that gives up on elapsed
    time still gives up, and no assertion changes.

    Do not use this where the wait is load-bearing: a case that waits for a
    service to actually come up needs real seconds, and shrinking the clock
    changes the answer rather than the duration. Those cases are listed in
    test_install_vps_no_channel.py and test_install_vps_defects.py.
    """
    _shim(bin_dir, "sleep", """#!/bin/sh
a="$1"
case "$a" in
  *[!0-9.]*|"") exec /bin/sleep "$a" ;;
esac
i=${a%%.*}; f=${a#*.}; [ "$f" = "$a" ] && f=0
h=$((i*100 + f*10))
h=$((h / %d))
[ "$h" -lt 1 ] && h=1
exec /bin/sleep "$(printf '%%d.%%02d' $((h/100)) $((h%%100)))"
""" % divisor)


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


def _repo(tmp_path, with_package=False, health="degraded", problem="",
          channel=""):
    src = tmp_path / "src"
    (src / "backend").mkdir(parents=True)
    (src / "deploy").mkdir()
    (src / "backend" / "requirements.txt").write_text("")
    (src / "backend" / "config.example.yaml").write_text(textwrap.dedent("""\
        deployment: "x"
        telegram:
          enabled: false
          token_env: STICK_TG_TOKEN
          allowed_users: []
        paths:
          data: ./data
        limits:
          workers: 4
        services:
          app_api: false
    """))
    if with_package:
        pkg = src / "backend" / "stick"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        # THE OLD NAME COMES TOO (12-22): the real tree keeps backend/solus as a
        # name for stick, and the installer still runs `python -m solus` and
        # `from solus import ...` so that an install of an older revision works
        # with the same script. A fixture without it is not the tree.
        import shutil as _sh
        (src / "backend" / "solus").mkdir()
        for _n in ("__init__.py", "__main__.py"):
            _sh.copy(os.path.join(HERE, "solus", _n), src / "backend" / "solus" / _n)
        # AN UPDATE-PATH CASE NEEDS solus.releases AT THE FIRST COMMIT (main
        # 12-17). install.sh records the version being replaced BEFORE it checks
        # out the new revision, so a fixture that only adds that module in its
        # second commit dies at "recorded the version being replaced" and never
        # reaches the step under test. Two people lost runs to that tonight. Add
        # it here, or in a commit made before the first install.
        # importable only when the working directory is backend/: the whole
        # point of the preflight fix
        # A WORKING AGENT WITH NO CHANNEL IS DEGRADED, NOT FAILED (main 12-16):
        # the default is what a healthy process with an unreachable channel
        # reports, because that is the case the install must finish on. The
        # FAILED case - process down, store will not open - is its own test.
        # THE DEGRADED STATUS CARRIES THE PROBLEM THAT MADE IT DEGRADED (12-17):
        # the real renderer builds this line out of the problems it found, so a
        # fixture that always says "no channel can reach it" cannot show the
        # case where the channel answers and something else is wrong.
        _status = ("ok" if health == "ok" else
                   "FAILED" if health == "FAILED" else
                   "degraded (the agent is up and its store opens; "
                   + (problem or "no channel can reach it") + ")")
        (pkg / "__main__.py").write_text(
            "import sys\n"
            "if '--check' in sys.argv:\n"
            "    print('config ok')\n"
            "if '--health' in sys.argv:\n"
            "    # the three lines the installer reads to decide the exit code\n"
            "    print('process:   up')\n"
            "    print('store:     opens')\n"
            f"    print('status:    {_status}')\n"
            + (f"    print('channel:   {channel}')\n" if channel else "")
            + (f"    print('problem:   {problem}')\n" if problem else "")
            + "if len(sys.argv) > 1 and sys.argv[1].endswith('.yaml'):\n"
            "    # the rehearsal path starts the app itself and waits for this\n"
            "    print('stick up')\n"
            # --health EXITS NON-ZERO WHEN IT REPORTS A PROBLEM (12-17): the
            # real one does, for a token Telegram rejects and for a network
            # hiccup alike, and that exit code is exactly what the rehearsal
            # path used to judge the whole install on. A shim that always
            # exited 0 would have made that defect untestable.
            f"sys.exit(0 if '--health' not in sys.argv or {health!r} == 'ok' else 1)\n")
    if with_package:
        # THE REAL BUILD LOGIC, NOT A SHIM (12-18): a case about which build the
        # process reports has to ask the code that answers that question. The
        # shim package has no buildinfo, and re-implementing it in a test would
        # be a second copy of the order it reads things in.
        import shutil as _shutil
        for _name in ("buildinfo.py", "releases.py"):
            _real = os.path.join(HERE, "stick", _name)
            if os.path.exists(_real):
                _shutil.copy(_real, src / "backend" / "stick" / _name)
        # AN UPDATE-PATH CASE NEEDS releases AT THE FIRST COMMIT: install.sh
        # records the version being replaced before it moves the checkout, and
        # releases.info() reads VERSION from the repo root.
        (src / "VERSION").write_text("1.0.0\n")
    (src / "deploy" / "stick.service").write_text("UNIT\n")
    (src / "deploy" / "stick.logrotate").write_text("LOGROTATE\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one"], cwd=src, check=True)
    return src


def _env(tmp_path, repo, bin_dir, **extra):
    env = dict(os.environ)
    # THE SWAP STEP READS THE KERNEL'S ACTIVE SET (12-19), so a test root
    # stages its own table: an empty one unless the case says otherwise. Without
    # this a case about creating a swapfile would pass or fail on whether the
    # machine running the suite happens to have swap.
    swaps = tmp_path / "swaps"
    if not swaps.exists():
        swaps.write_text("Filename\tType\tSize\tUsed\tPriority\n")
    env.update({
        "STICK_SWAPS_FILE": str(swaps),
        "PATH": f"{bin_dir}:{env['PATH']}",
        "STICK_ROOT": str(tmp_path / "root"),
        "STICK_REPO": str(repo),
        "STICK_BRANCH": "main",
        "STICK_TEST_FAST": "1",
        "STICK_TG_TOKEN": "123:fake",
        "STICK_TG_USER_ID": "424242",
        "OPENROUTER_API_KEY": "sk-or-test",
        "PYTHONPATH": "",
    })
    env.update({k: str(v) for k, v in extra.items()})
    return env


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


class _Api:
    """The app API as the install sees it: /v1/health with a bearer token.

    The install's no-op rule asks the running process which build it is on, so
    a case that wants a no-op needs a box whose API answers. One of these is a
    real HTTP server on a real port, and `build` is what it reports.
    """

    def __init__(self):
        self.build = ""
        self.seen = []
        api = self

        class _H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):               # noqa: N802 - http.server API
                api.seen.append((self.path,
                                 self.headers.get("Authorization", "")))
                body = json.dumps({"ok": True, "build": api.build}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _point_the_box_at(tmp_path, api, on=True):
    """Give the installed box the config and token an API-exposing box has.

    install.sh writes services.app_api: false and leaves an existing config
    alone, so a box that turned it on is this edit plus the token the app
    writes when it first serves.
    """
    cfg = tmp_path / "root/etc/stick/config.yaml"
    text = cfg.read_text()
    if on:
        assert "app_api: false" in text, text
        text = text.replace("app_api: false", "app_api: true")
        if "app_port:" not in text:
            text = text.replace("  app_api: true",
                                "  app_api: true\n  app_port: %d" % api.port)
        cfg.write_text(text)
    data = tmp_path / "root/var/lib/stick/data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "app_token").write_text("tok-123", encoding="utf-8")


def _step_reached(out: str) -> str:
    """The last step marker the install printed, e.g. '7/9'."""
    steps = re.findall(r"\[(\d+)/9\]", out)
    return f"{steps[-1]}/9" if steps else "none"


def _failed_step(out: str) -> str:
    m = re.search(r"It stopped at step (\S+) \((.+?)\), exit code (\d+)",
                  out)
    return f"step {m.group(1)} ({m.group(2)}), exit {m.group(3)}" if m else ""


__all__ = [
    "HERE",
    "SCRIPT",
    "_shim",
    "_small_host_shim",
    "_zfs_swap_shims",
    "_venv_shim",
    "_repo",
    "_env",
    "_venv_shim_failing_pip",
    "_venv_shim_unreachable_pip",
    "_step_reached",
    "_failed_step",
    "_fast_sleep",
]
