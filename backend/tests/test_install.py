"""The install is one command and a box that comes back after a reboot
(12-16).

The script runs for real, into a temp root, with a fake systemctl on PATH
that records what it was asked to do and a local git repo as the source.
Nothing is installed on this host and nothing is deployed.
"""
import os
import shutil
import subprocess
import textwrap

import pytest

from install_vps_support import _Api, _point_the_box_at

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "..", "deploy", "install.sh")


def _repo(tmp_path):
    """A local repo shaped like solus, so the clone step is real."""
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
    # THE UNIT THE REPO CARRIES, NOT A PLACEHOLDER (12-18): this used to write
    # "UNIT", so the installed-unit assertion below could only ever read a
    # stub and row 106's marker proved nothing about the unit that lands on a
    # hosted box. Copying the real file costs nothing and makes the assertion
    # about the thing the row names.
    (src / "deploy" / "solus.service").write_text(
        open(os.path.join(os.path.dirname(SCRIPT), "solus.service")).read())
    (src / "deploy" / "solus.logrotate").write_text("LOGROTATE\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one"], cwd=src, check=True)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)],
                   check=True)
    return bare


def _fakebin(tmp_path):
    """systemctl that records its calls, plus a runuser that just runs."""
    b = tmp_path / "fakebin"
    b.mkdir()
    log = tmp_path / "systemctl.log"
    (b / "systemctl").write_text(textwrap.dedent(f"""\
        #!/bin/sh
        echo "$@" >> {log}
        exit 0
    """))
    (b / "runuser").write_text("#!/bin/sh\nshift 2\nexec \"$@\"\n")
    for name in ("systemctl", "runuser"):
        os.chmod(b / name, 0o755)
    return b, log


def _env(tmp_path, repo, fakebin):
    env = dict(os.environ)
    env.update({
        "PATH": f"{fakebin}:{env['PATH']}",
        "STICK_ROOT": str(tmp_path / "root"),
        "STICK_REPO": str(repo),
        "STICK_BRANCH": "main",
        "STICK_TEST_FAST": "1",
        "STICK_TG_TOKEN": "123:fake",
        "STICK_TG_USER_ID": "424242",
        "OPENROUTER_API_KEY": "sk-or-test",
    })
    return env


def _install(tmp_path, repo, fakebin, *args):
    return subprocess.run(["bash", SCRIPT, *args], env=_env(tmp_path, repo,
                                                            fakebin),
                          capture_output=True, text=True, timeout=120)


def _root(tmp_path):
    return tmp_path / "root"


def test_one_command_installs_everything_it_needs(tmp_path):
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    r = _install(tmp_path, repo, fakebin)
    assert r.returncode == 0, r.stdout + r.stderr
    root = _root(tmp_path)
    # the code, the data dir with the right mode, the config path
    assert (root / "opt/solus/backend/requirements.txt").exists()
    data = root / "var/lib/solus"
    assert data.is_dir() and (data.stat().st_mode & 0o777) == 0o700
    assert (data / "data").is_dir()
    cfg = root / "etc/solus/config.yaml"
    assert cfg.exists() and (cfg.stat().st_mode & 0o777) == 0o640
    assert "allowed_users: [424242]" in cfg.read_text()
    env = root / "etc/solus/solus.env"
    assert env.exists() and (env.stat().st_mode & 0o777) == 0o600
    assert "OPENROUTER_API_KEY=sk-or-test" in env.read_text()
    # the unit, the operator command, the rotation rule
    assert (root / "etc/systemd/system/solus.service").exists()
    # AND THE UNIT THAT LANDED ON THE BOX, READ AS DIRECTIVES (12-18): a
    # hosted deploy is proven by what the installer wrote under
    # /etc/systemd/system, and a substring is not a directive - appending to
    # the value used to leave the marker true.
    installed = (root / "etc/systemd/system/solus.service").read_text()
    assert _directive(installed, "Restart") == ["always"], installed
    assert _directive(installed, "WantedBy") == ["multi-user.target"], \
        installed
    assert (root / "usr/local/bin/solus-ctl").exists()
    assert (root / "etc/logrotate.d/solus").exists()
    # and it was enabled (starts on boot) and started
    calls = log.read_text()
    assert "daemon-reload" in calls and "enable solus" in calls
    assert "restart solus" in calls


def _directive(unit, key):
    """The values a unit gives a directive, one per line it appears on.

    A SUBSTRING IS NOT A DIRECTIVE (12-18). This test used to assert
    `"Restart=always" in unit`, which stays true if the value is appended to
    ("Restart=always and more"), so the marker for row 106 named a check that
    could not fail for the thing it names. Reading the value between the `=`
    and the end of the line is what bites.
    """
    return [line.split("=", 1)[1].strip() for line in unit.splitlines()
            if line.strip().startswith(key + "=")]


def test_the_unit_restarts_on_failure_starts_on_boot_and_is_not_root():
    unit = open(os.path.join(os.path.dirname(SCRIPT), "solus.service")).read()
    assert _directive(unit, "Restart") == ["always"], _directive(unit,
                                                                 "Restart")
    assert _directive(unit, "WantedBy") == ["multi-user.target"]
    assert _directive(unit, "User") == ["solus"]
    assert _directive(unit, "ReadWritePaths") == ["/var/lib/solus"]


def test_a_broken_config_stops_at_the_preflight_instead_of_looping():
    """Row 106: the unit checks the config before every start.

    The preflight has to run the same interpreter on the same config file
    the service starts with, or it checks something other than what is about
    to run. And a start that cannot recover has to stop: Restart=always with
    no start limit would flap for ever.
    """
    unit = open(os.path.join(os.path.dirname(SCRIPT), "solus.service")).read()
    start = _directive(unit, "ExecStart")
    pre = _directive(unit, "ExecStartPre")
    assert len(start) == 1 and len(pre) == 1, (start, pre)
    python, *_, config = start[0].split()
    assert pre[0].split() == [python, "-m", "stick", "--check", config], pre
    assert _directive(unit, "Type") == ["simple"]
    assert _directive(unit, "StartLimitIntervalSec") \
        and _directive(unit, "StartLimitBurst"), unit


def test_logs_have_a_rotation_rule_that_bounds_them():
    rule = open(os.path.join(os.path.dirname(SCRIPT),
                             "solus.logrotate")).read()
    assert "weekly" in rule and "rotate 4" in rule
    assert "/var/lib/solus" in rule
    assert "missingok" in rule


def test_a_restart_after_a_kill_is_what_the_unit_is_for(tmp_path):
    """The restart policy is the unit's, so the test proves the unit says
    so and that install enabled it; a real systemd is not on this host."""
    unit = open(os.path.join(os.path.dirname(SCRIPT), "solus.service")).read()
    assert "Restart=always" in unit and "RestartSec=" in unit
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    assert _install(tmp_path, repo, fakebin).returncode == 0
    assert "enable solus" in log.read_text()


def test_a_second_run_with_nothing_new_is_a_no_op(tmp_path):
    """The upgrade path with nothing to upgrade: it says so and stops,
    without touching the data or the config. A real upgrade (a newer
    revision, a migration, a rollback) is tests/test_upgrade.py.

    NOTHING NEW NOW INCLUDES THE PROCESS (main 12-18): the install asks the
    running process which build it is on and restarts unless the answer is the
    code on disk, so a no-op case needs a box whose API answers. That is what
    the server here is; without it the run would restart, correctly."""
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    assert _install(tmp_path, repo, fakebin).returncode == 0
    root = _root(tmp_path)
    api = _Api()
    api.build = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True, check=True).stdout.strip()
    _point_the_box_at(tmp_path, api)
    his = root / "var/lib/solus/data/solus.db"
    his.write_text("his memory")
    cfg = root / "etc/solus/config.yaml"
    before = cfg.read_text()
    calls_before = log.read_text().count("restart solus")
    r = _install(tmp_path, repo, fakebin)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already current" in r.stdout
    assert his.read_text() == "his memory"
    assert cfg.read_text() == before
    # nothing was restarted for a no-op
    assert log.read_text().count("restart solus") == calls_before
    api.stop()


def test_rollback_with_no_record_says_so_and_keeps_the_data(tmp_path):
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    assert _install(tmp_path, repo, fakebin).returncode == 0
    root = _root(tmp_path)
    (root / "var/lib/solus/data/solus.db").write_text("his memory")
    r = _install(tmp_path, repo, fakebin, "--rollback")
    assert r.returncode != 0
    assert "no previous version recorded" in (r.stdout + r.stderr)
    assert (root / "var/lib/solus/data/solus.db").read_text() == "his memory"


def test_rollback_with_nothing_recorded_says_so(tmp_path):
    repo = _repo(tmp_path)
    fakebin, _ = _fakebin(tmp_path)
    r = _install(tmp_path, repo, fakebin, "--rollback")
    assert r.returncode != 0
    assert "nothing to roll back to" in (r.stdout + r.stderr)


def test_uninstall_keeps_his_data_unless_he_asks(tmp_path):
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    assert _install(tmp_path, repo, fakebin).returncode == 0
    root = _root(tmp_path)
    (root / "var/lib/solus/data/solus.db").write_text("his memory")
    r = _install(tmp_path, repo, fakebin, "--uninstall")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (root / "opt/solus").exists()
    assert not (root / "etc/systemd/system/solus.service").exists()
    # his data and config are untouched
    assert (root / "var/lib/solus/data/solus.db").read_text() == "his memory"
    assert (root / "etc/solus/config.yaml").exists()
    assert "kept:" in r.stdout and "var/lib/solus" in r.stdout


def test_uninstall_with_purge_removes_them_too(tmp_path):
    repo = _repo(tmp_path)
    fakebin, _ = _fakebin(tmp_path)
    assert _install(tmp_path, repo, fakebin).returncode == 0
    root = _root(tmp_path)
    (root / "var/lib/solus/data/solus.db").write_text("his memory")
    r = _install(tmp_path, repo, fakebin, "--uninstall", "--purge")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (root / "var/lib/solus").exists()
    assert not (root / "etc/solus").exists()


def test_a_dry_run_changes_nothing(tmp_path):
    repo = _repo(tmp_path)
    fakebin, _ = _fakebin(tmp_path)
    env = _env(tmp_path, repo, fakebin)
    env["STICK_DRY_RUN"] = "1"
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0
    assert "dry run finished" in r.stdout
    assert not (_root(tmp_path) / "opt/solus").exists()


def test_the_secrets_can_come_from_a_file_instead_of_the_command_line(
        tmp_path):
    """A secret on the command line is a secret in the journal (12-16)."""
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    secrets = tmp_path / "solus-secrets"
    secrets.write_text("STICK_TG_TOKEN=999:from-file\nSTICK_TG_USER_ID=777\n"
                       "OPENROUTER_API_KEY=sk-or-from-file\n", encoding="utf-8")
    os.chmod(secrets, 0o600)
    env = {k: v for k, v in _env(tmp_path, repo, fakebin).items()
           if k not in ("STICK_TG_TOKEN", "STICK_TG_USER_ID",
                        "OPENROUTER_API_KEY")}
    r = subprocess.run(["bash", SCRIPT, "--secrets", str(secrets)], env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    body = (_root(tmp_path) / "etc/solus/solus.env").read_text()
    assert "STICK_TG_TOKEN=999:from-file" in body
    assert "OPENROUTER_API_KEY=sk-or-from-file" in body
    cfg = (_root(tmp_path) / "etc/solus/config.yaml").read_text()
    assert "allowed_users: [777]" in cfg


def test_a_secret_on_the_command_line_is_called_out(tmp_path):
    """The caller's own command line is what systemd records, so the warning
    looks there - and the install still runs, because refusing would leave the
    operator with no install and the token recorded anyway."""
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    env = {k: v for k, v in _env(tmp_path, repo, fakebin).items()
           if k not in ("STICK_TG_TOKEN", "STICK_TG_USER_ID",
                        "OPENROUTER_API_KEY")}
    # the assignment sits on the PARENT's command line, the way it does under
    # `sudo SOLUS_TG_TOKEN=... bash install.sh`: the parent stays alive as the
    # script's parent, which is exactly what systemd records
    line = (f"STICK_TG_TOKEN=123:fake STICK_TG_USER_ID=424242 "
            f"OPENROUTER_API_KEY=sk-or-test bash {SCRIPT}; :")
    r = subprocess.run(["bash", "-c", line], env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WARNING" in r.stderr and "journal" in r.stderr, r.stderr
    assert "sk-or-test" in (_root(tmp_path) / "etc/solus/solus.env").read_text()
def test_the_env_file_names_a_host_workspace(tmp_path):
    """The app's workspace must be a path the install made, on every box.

    It was written only when the shell-user check passed, and nothing else
    sets it - so on a box where that check failed the app fell back to its
    default, which was the Android shared-storage path. The install creates
    /var/lib/solus-work either way, so the setting follows it (main 12-16).
    """
    repo = _repo(tmp_path)
    fakebin, log = _fakebin(tmp_path)
    r = _install(tmp_path, repo, fakebin)
    assert r.returncode == 0, r.stdout + r.stderr
    root = _root(tmp_path)
    env = (root / "etc/solus/solus.env").read_text()
    line = next((ln for ln in env.splitlines()
                 if ln.startswith("STICK_WORKSPACE_ROOT=")), "")
    assert line, f"the env file names no workspace:\n{env}"
    value = line.split("=", 1)[1].strip()
    assert value.endswith("/var/lib/solus-work"), value
    assert not value.startswith("/storage"), value
