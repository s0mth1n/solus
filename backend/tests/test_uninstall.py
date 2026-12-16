"""Removing it leaves nothing behind that it did not put there (12-16).

An uninstall used to remove a list of paths it had been told about, so anything
newer than that list stayed on the box for good: the logrotate rule, the shell
user, its folder, the swapfile. The install now writes a manifest of what it
created, as it creates it, and the uninstall removes exactly that and prints
each one.

Two tests: the manifest covers what the install makes, and an install followed
by an uninstall leaves the tree as it was - with his data and config still
there, because those are his.
"""
import os
import subprocess
import textwrap

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "..", "deploy", "install.sh")


def _repo(tmp_path):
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
    (src / "deploy" / "solus.service").write_text("UNIT\n")
    (src / "deploy" / "solus.logrotate").write_text("LOGROTATE\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one"], cwd=src, check=True)
    return src


def _bin(tmp_path):
    b = tmp_path / "fakebin"
    b.mkdir()
    for name in ("systemctl", "useradd", "userdel", "groupadd", "groupdel",
                 "usermod", "getent"):
        p = b / name
        p.write_text("#!/bin/sh\nexit 0\n")
        os.chmod(p, 0o755)
    return b


def _env(tmp_path, repo, bin_dir):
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
    })
    return env


def _run(env, *args):
    return subprocess.run(["bash", SCRIPT, *args], env=env,
                          capture_output=True, text=True, timeout=180)


def _tree(path):
    out = set()
    for base, dirs, files in os.walk(path):
        for name in dirs + files:
            out.add(os.path.relpath(os.path.join(base, name), path))
    return out


def test_the_install_writes_a_manifest_of_what_it_created(tmp_path):
    repo = _repo(tmp_path)
    env = _env(tmp_path, repo, _bin(tmp_path))
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    root = tmp_path / "root"
    manifest = root / "etc/solus/install-manifest.txt"
    assert manifest.exists()
    entries = manifest.read_text().split()
    # the things an uninstall has to know about, or they stay on the box
    assert str(root / "opt/solus") in entries
    assert str(root / "etc/systemd/system/solus.service") in entries
    assert str(root / "usr/local/bin/solus-ctl") in entries
    assert f"logrotate:{root}/etc/logrotate.d/solus" in entries
    # and not his data: that is his
    assert str(root / "var/lib/solus") not in entries


def test_uninstall_leaves_only_what_he_put_there(tmp_path):
    repo = _repo(tmp_path)
    env = _env(tmp_path, repo, _bin(tmp_path))
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    root = tmp_path / "root"
    # something of his, next to the config
    his = root / "etc/solus/notes-of-mine.txt"
    his.write_text("mine\n")
    before = _tree(root)

    u = _run(env, "--uninstall")
    assert u.returncode == 0, u.stdout + u.stderr
    after = _tree(root)
    # every path the install made is gone
    assert not (root / "opt/solus").exists()
    assert not (root / "etc/systemd/system/solus.service").exists()
    assert not (root / "usr/local/bin/solus-ctl").exists()
    assert not (root / "etc/logrotate.d/solus").exists()
    # his data and config are kept, and so is the one file he wrote
    assert (root / "var/lib/solus").is_dir()
    assert (root / "etc/solus/config.yaml").exists()
    assert his.exists()
    # and it says what it removed
    assert "removed:" in u.stdout
    assert "solus.service" in u.stdout
    assert "kept:" in u.stdout
    assert "nothing else was touched" in u.stdout
    # nothing of the install's is left that was not there before
    left = {p for p in after if p not in before}
    assert not left, f"left behind: {sorted(left)}"


def test_purge_removes_his_data_too_and_only_when_asked(tmp_path):
    repo = _repo(tmp_path)
    env = _env(tmp_path, repo, _bin(tmp_path))
    assert _run(env).returncode == 0
    root = tmp_path / "root"
    u = _run(env, "--uninstall", "--purge")
    assert u.returncode == 0, u.stdout + u.stderr
    assert not (root / "var/lib/solus").exists()
    assert not (root / "etc/solus").exists()
    assert "--purge" in u.stdout


def test_the_manifest_names_the_shell_user_the_install_makes():
    """A user is not a path, so an uninstall can only remove it when the
    manifest says so. The install makes the shell user and its group, so it
    records both, and only when it made them: one it found is not its own.
    """
    src = open(SCRIPT, encoding="utf-8").read()
    created = src.index("created %s (a system user")
    assert created < src.index('record "user:$SHELL_USER"')
    assert created < src.index('record "group:$SHELL_USER"')
    # the branch that finds it already there records nothing
    found = src.split('elif id -u "$SHELL_USER"', 1)[1].split("\nelse\n", 1)[0]
    assert "record" not in found, found


def test_an_uninstall_says_when_the_install_it_reads_never_finished(tmp_path):
    """A manifest from a stopped install names only what that install got to.
    The uninstall removes that, and says so rather than implying it found
    everything the install ever made."""
    repo = _repo(tmp_path)
    env = _env(tmp_path, repo, _bin(tmp_path))
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    root = tmp_path / "root"
    manifest = root / "etc/solus/install-manifest.txt"
    lines = manifest.read_text().splitlines()
    lines[0] = "# incomplete: this install stopped before its last step"
    manifest.write_text("\n".join(lines) + "\n")
    u = _run(env, "--uninstall")
    assert u.returncode == 0, u.stdout + u.stderr
    assert "stopped before its last step" in u.stdout, u.stdout
    # and it still removed what the manifest did name
    assert not (root / "opt/solus").exists()
