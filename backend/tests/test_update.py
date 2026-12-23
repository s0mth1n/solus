"""A box updates itself from chat, behind a card (12-16).

An upgrade is the same install command again, which needs a shell on the box
and a token in the environment. `/update` says what is installed and what the
box would run; `/update now` puts that exact command behind an approval card
and then runs it. Nothing here pulls anything itself: the installer already
fetches, preflights the migration on a copy, records what it replaces and
restarts, and a second implementation of that would be a second way to lose his
data.

These tests cover the module the command calls: what it says on a box that was
not installed by the installer, what it says when there is no token, and that
it refuses to run rather than half-run.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

HERE = os.path.dirname(os.path.abspath(__file__))

from stick import update


def _fake_sudo(tmp_path, monkeypatch, allow=True):
    """sudo on PATH: the -l probe answers as `allow` says, and the real command
    is run as it would be. Keeps the test off the box's real sudo rules."""
    b = tmp_path / "fakebin"
    b.mkdir(exist_ok=True)
    p = b / "sudo"
    if allow:
        p.write_text("#!/bin/sh\n"
                     'if [ "$2" = "-l" ]; then exit 0; fi\n'
                     'shift 1\nexec "$@"\n')
    else:
        p.write_text("#!/bin/sh\necho 'sudo: a password is required' >&2\n"
                     "exit 1\n")
    os.chmod(p, 0o755)
    monkeypatch.setenv("PATH", f"{b}:{os.environ['PATH']}")
    return b


def _checkout(tmp_path, installer=True):
    p = tmp_path / "opt" / "solus"
    (p / "backend").mkdir(parents=True)
    if installer:
        (p / "deploy").mkdir()
        (p / "deploy" / "install.sh").write_text("#!/bin/sh\nexit 0\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=p, check=True)
    (p / "VERSION").write_text("1.0.0\n")
    subprocess.run(["git", "add", "-A"], cwd=p, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one"], cwd=p, check=True)
    return str(p)


def test_a_box_the_installer_never_touched_says_so(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
    st = update.state(str(tmp_path / "nothing-here"))
    assert st["managed"] is False
    assert "no install at" in st["why"]
    assert "cannot update itself" in update.report(st)
    r = update.run(str(tmp_path / "nothing-here"))
    assert r["ok"] is False and r["rc"] == -1


def test_a_checkout_without_the_installer_is_not_updatable(tmp_path,
                                                           monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
    prefix = _checkout(tmp_path, installer=False)
    st = update.state(prefix)
    assert st["managed"] is False
    assert "no deploy/install.sh" in st["why"]


def test_without_a_token_it_says_why_it_cannot_fetch(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    st = update.state(prefix)
    assert st["managed"] is True
    assert st["revision"]                     # a real short rev
    assert st["branch"] == "main"
    assert st["can_run"] is False
    assert "no GitHub token" in st["why"]
    text = update.report(st)
    assert "Installed:" in text and "cannot update this box yet" in text
    r = update.run(prefix)
    assert r["ok"] is False


def test_the_card_quotes_the_command_that_will_actually_run(tmp_path,
                                                            monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    token = tmp_path / "git-token"
    token.write_text("not-a-real-token\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    st = update.state(prefix)
    assert st["can_run"] is True
    # the command is the installer's own upgrade, named in full
    assert st["command"].endswith(
        f"bash {prefix}/deploy/install.sh --upgrade")
    assert "-n bash" in st["command"]
    text = update.report(st)
    assert st["command"] in text
    assert "/update now" in text
    assert "not-a-real-token" not in text


def test_it_runs_the_installer_rather_than_pulling_by_itself(tmp_path,
                                                             monkeypatch):
    """The fake installer writes what it was asked to do, so the test can see
    that the upgrade ran the installer's own path and nothing else."""
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    marker = tmp_path / "ran.txt"
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write(f'#!/bin/sh\nprintf "%s\\n" "$*" > {marker}\nexit 0\n')
    token = tmp_path / "git-token"
    token.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    r = update.run(prefix)
    assert r["ok"] is True, r
    assert marker.read_text().strip() == "--upgrade"
    # THIS INSTALLER CHANGES NOTHING, SO NOTHING WAS UPDATED (12-19). The
    # assertion here used to be "Updated.", which is the false sentence the
    # summary no longer prints: an exit code is not a moved revision.
    assert "revision did not move" in update.summary(r, prefix)


def test_a_failed_update_says_nothing_was_replaced(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write("#!/bin/sh\necho 'the preflight failed (above). Nothing was "
                "started.'\nexit 1\n")
    token = tmp_path / "git-token"
    token.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    r = update.run(prefix)
    assert r["ok"] is False
    text = update.summary(r, prefix)
    assert "did not finish" in text and "preflight failed" in text


# ------------------------------------------------------------ privilege
def test_without_root_or_a_sudo_rule_it_refuses_and_changes_nothing(
        tmp_path, monkeypatch):
    """The service runs as a normal user and the installer needs root. The
    refusal has to come before anything starts."""
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    marker = tmp_path / "ran.txt"
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write(f'#!/bin/sh\nprintf ran > {marker}\nexit 0\n')
    token = tmp_path / "git-token"
    token.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    _fake_sudo(tmp_path, monkeypatch, allow=False)
    st = update.state(prefix)
    assert st["can_run"] is False
    assert "needs root" in st["why"] and "sudo rule" in st["why"]
    assert "sudo -n" not in st["command"]      # nothing that cannot work
    assert "cannot update this box yet" in update.report(st)
    r = update.run(prefix)
    assert r["ok"] is False and r.get("refused") is True
    assert not marker.exists()
    assert "nothing was changed" in update.summary(r)


def test_the_privileged_path_runs_the_installer_as_root(tmp_path,
                                                        monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    marker = tmp_path / "ran.txt"
    seen = tmp_path / "argv.txt"
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write(f'#!/bin/sh\nprintf "%s\\n" "$*" > {marker}\n'
                f'printf "%s\\n" "$0" > {seen}\nexit 0\n')
    token = tmp_path / "git-token"
    token.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    _fake_sudo(tmp_path, monkeypatch)
    st = update.state(prefix)
    assert st["privilege"] == "sudo"
    assert st["can_run"] is True
    assert st["command"].endswith(f"bash {prefix}/deploy/install.sh --upgrade")
    assert "-n bash" in st["command"]      # the card quotes this
    r = update.run(prefix)
    assert r["ok"] is True, r
    assert marker.read_text().strip() == "--upgrade"


def test_the_real_installer_refuses_a_non_root_upgrade(tmp_path):
    """The second line of defence: even if something ran it as the service
    user, the installer stops at its own root check instead of half-upgrading."""
    import subprocess
    script = os.path.join(os.path.dirname(os.path.dirname(HERE)),
                          "deploy", "install.sh")
    if not os.path.exists(script):
        import pytest
        pytest.skip("no installer in this tree")
    if os.geteuid() == 0:
        import pytest
        pytest.skip("running as root: this test is about a non-root refusal")
    env = {k: v for k, v in os.environ.items()
           if k not in ("SOLUS_ROOT", "SOLUS_DRY_RUN")}
    env.pop("SOLUS_TEST_FAST", None)
    r = subprocess.run(["bash", script, "--upgrade"], env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode != 0
    assert "run as root" in (r.stdout + r.stderr)


# ------------------------------------------------------------ the operator
def test_stick_ctl_hands_the_config_along_and_it_is_not_a_subcommand():
    """solus-ctl passes the config path to every mode; --update must not read
    it as a subcommand and print usage instead of the report."""
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = update.main(["/etc/solus/config.yaml"])
    out = buf.getvalue()
    assert rc in (0, 1)
    assert "usage:" not in out
    assert "Installed:" in out or "cannot update" in out


def test_the_report_line_says_whether_the_box_can_update_itself(tmp_path,
                                                                monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.setenv("SOLUS_PREFIX", str(tmp_path / "nothing"))
    from stick import boxreport
    cfg = tmp_path / "config.yaml"
    (tmp_path / "data").mkdir()
    cfg.write_text(f"deployment: x\nservices:\n  app_api: true\n"
                   f"paths:\n  data: {tmp_path}/data\nproviders:\n"
                   f"  - name: p\n    base_url: http://127.0.0.1:9/v1\n"
                   f"    api_key_env: NOPE\n    model: m\n    keyless: true\n")
    r = boxreport.collect(str(cfg))
    sec = [s for s in r["sections"] if s["name"] == "update"][0]
    assert sec["ok"] is False
    assert sec["line"].startswith("update: ")
    assert "cannot update" in sec["line"]
