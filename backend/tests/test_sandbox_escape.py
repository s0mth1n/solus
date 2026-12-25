"""Shell safety: the ways out, tried.

Every test here is an escape attempt or the proof that the escape is shut:
a bwrap the agent can replace, a launcher that confines nothing, a command
that must not run when the box promised a sandbox, a symlink out of the
workspace, and a real write that must not reach the host.
"""
import os
import stat
import tempfile

import pytest

from stick import sandbox, shellrun


def _fake_launcher(directory: str, body: str) -> str:
    path = os.path.join(directory, "bwrap")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    os.chmod(path, 0o755)
    return path


PASSTHROUGH = """#!/bin/sh
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--" ]; then shift; break; fi
  shift
done
exec "$@"
"""


def _go(cmd, cwd, **kw):
    with tempfile.TemporaryFile() as f:
        kw.setdefault("data_dir", tempfile.mkdtemp())
        rc, note = shellrun.run(cmd, cwd, 10, f, **kw)
        f.seek(0)
        return rc, note, f.read().decode()


def test_a_bwrap_the_agent_can_write_is_not_a_sandbox():
    with tempfile.TemporaryDirectory() as d:
        fake = _fake_launcher(d, PASSTHROUGH)
        with pytest.raises(sandbox.SandboxError) as e:
            sandbox.resolve_launcher("bwrap", custom=fake, writable_roots=(d,))
        assert e.value.reason == "agent_writable"


def test_a_launcher_this_user_can_rewrite_is_refused():
    with tempfile.TemporaryDirectory() as d:
        fake = _fake_launcher(d, PASSTHROUGH)
        with pytest.raises(sandbox.SandboxError) as e:
            sandbox.resolve_launcher("bwrap", custom=fake)
        assert e.value.reason in ("unprotected_installation", "agent_writable")


def test_launcher_lookup_ignores_the_agents_own_path():
    """A directory the agent can write to must not be able to put its own
    bwrap in front of the real one: the lookup uses the system path."""
    with tempfile.TemporaryDirectory() as d:
        fake = _fake_launcher(d, PASSTHROUGH)
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
        try:
            try:
                found = sandbox.resolve_launcher("bwrap")
            except sandbox.SandboxError as e:
                assert e.reason == "launcher_missing"
                found = ""
            assert found != fake
        finally:
            os.environ.pop("PATH", None)


def test_a_launcher_that_confines_nothing_fails_the_probe():
    """The probe is the difference between 'bwrap exists' and 'bwrap works':
    a pass-through script exits 0 and confines nothing."""
    with tempfile.TemporaryDirectory() as d:
        fake = _fake_launcher(d, PASSTHROUGH)
        ws = os.path.join(d, "ws")
        os.makedirs(ws)
        ok, why, detail, _no_proc = sandbox.probe(ws, fake, use_cache=False)
        # the canary outside was reachable, so whatever the exact reason,
        # this launcher is not a sandbox and nothing may believe it is
        assert ok is False
        assert why in ("probe_leaked", "probe_no_write", "probe_failed",
                       "probe_launcher_failed", "probe_workspace_unwritable",
                       "probe_could_not_run"), \
            (why, detail)


def test_the_real_sandbox_passes_the_probe():
    st = sandbox.state("/tmp", use_cache=False)
    if st["state"] != "passed":
        pytest.skip("no usable bwrap on this box: " + st["reason"])
    assert st["launcher"] and st["launcher"] != "bwrap"




def _no_ladder(monkeypatch):
    """No rung of the confinement ladder is available on this box (12-19).

    These tests are about what happens when NOTHING can confine the command,
    so the ladder has to be taken down: landlock and firejail are the other
    two rungs, and a box that has them is a box that confines.
    """
    from stick import confinement, landlock, sandbox as sb
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0, "why": ""})
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "not attempted"})

    def _gone(*a, **k):
        raise sb.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(sb, "resolve_launcher", _gone)
    confinement.reset()


def test_require_refuses_instead_of_running_unconfined(monkeypatch):
    _no_ladder(monkeypatch)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    with tempfile.TemporaryDirectory() as d:
        target = os.path.join(d, "escaped")
        rc, note, out = _go(f"echo x > {target}", d, require=True)
        assert rc == 126 and "refused" in note
        assert "bubblewrap is not installed" in note
        assert not os.path.exists(target)
        assert out == ""


def test_without_require_it_runs_and_says_there_is_no_sandbox(monkeypatch):
    _no_ladder(monkeypatch)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    with tempfile.TemporaryDirectory() as d:
        rc, note, out = _go("echo hi", d, require=False)
        assert rc == 0 and "no sandbox" in note and "hi" in out


# A data folder that is NOT under /tmp: these tests work in /tmp itself, and a
# folder inside the working folder is covered by it, so the bind would be
# refused before the argv this test is about exists.
_APP_DATA = os.path.join(os.sep, "nonexistent-stick-data")


def test_a_command_that_needs_the_network_loses_its_isolation(monkeypatch):
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "passed", "reason": "",
                                 "launcher": "/bin/bwrap"})
    assert "--unshare-net" in shellrun.bwrap_argv(
        "ls", "/tmp", "/bin/sh", False, data_dir=_APP_DATA)
    assert "--unshare-net" not in shellrun.bwrap_argv(
        "git push origin main", "/tmp", "/bin/sh", True, data_dir=_APP_DATA)


def test_the_argv_starts_with_the_approved_launcher():
    argv = sandbox.build_argv("ls", "/tmp", "/tmp", launcher="/usr/bin/bwrap")
    assert argv[0] == "/usr/bin/bwrap"
    assert "--die-with-parent" in argv and "--unshare-pid" in argv
    assert "--chdir" in argv


def test_no_launcher_means_no_sandboxed_argv(monkeypatch):
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    assert shellrun.bwrap_argv("ls", "/tmp", "/bin/sh", False,
                               data_dir=tempfile.mkdtemp()) == []


def test_a_symlink_out_of_the_workspace_is_refused(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        ws = os.path.join(d, "Stick")
        os.makedirs(ws)
        outside = os.path.join(d, "private")
        os.makedirs(outside)
        with open(os.path.join(outside, "secret"), "w", encoding="utf-8") as f:
            f.write("not yours")
        os.symlink(outside, os.path.join(ws, "link"))
        monkeypatch.setenv("STICK_WORKSPACE_ROOT", ws)
        shellrun._STATE.clear()
        bad = shellrun.confine_cmd("cat link/secret", ws, confined=True)
        assert bad and bad[0][2] in ("outside", "unready")
        # a trailing slash makes rm follow the link, and a redirect through
        # it writes on the far side
        for cmd in ("rm -rf link/", "echo pwned > link/secret"):
            bad_w = shellrun.confine_cmd(cmd, ws, confined=True)
            assert bad_w and bad_w[0][2] in ("outside", "unready"), cmd


def test_a_write_outside_the_workspace_never_reaches_the_host():
    """The real thing: inside the sandbox, /tmp is a private tmpfs, so a
    command that writes there changes nothing of his."""
    st = shellrun.sandbox_state()
    if st["state"] != "passed":
        pytest.skip("no usable bwrap on this box: " + (st.get("reason") or ""))
    canary = os.path.join(tempfile.gettempdir(), "stick-escape-canary")
    try:
        os.unlink(canary)
    except OSError:
        pass
    with tempfile.TemporaryDirectory() as d:
        rc, note, out = _go(f"echo pwned > {canary}; echo done", d)
        assert rc == 0, (rc, note, out)
    assert not os.path.exists(canary)


def test_a_read_outside_the_workspace_is_not_available_inside():
    st = shellrun.sandbox_state()
    if st["state"] != "passed":
        pytest.skip("no usable bwrap on this box: " + (st.get("reason") or ""))
    with tempfile.TemporaryDirectory() as d:
        secret = os.path.join(d, "host-secret")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("private")
        ws = os.path.join(d, "ws")
        os.makedirs(ws)
        rc, note, out = _go(f"cat {secret}", ws)
        assert rc != 0 and "private" not in out


def test_the_probe_checks_the_network_too():
    """A command that can still open a socket is not confined, whatever the
    filesystem binds say. The proof box passed this probe while a shell
    command reached the network, and the app then said "sandboxed"."""
    from stick import sandbox
    script = sandbox._probe_script("/tmp/canary")
    assert "create_connection" in script
    assert "1.1.1.1" in script
    # and it is skipped, not failed, where there is no python3 to ask
    assert "command -v python3" in script


def test_the_probe_uses_the_real_workspace_and_checks_the_keys(tmp_path):
    """Probing a private temp folder proved bwrap can confine something. On the
    proof box that passed while a real command in /var/lib/stick-work read the
    keys. The probe now runs the argv a real command gets, in the folder it
    gets, and reads the env file from inside."""
    from stick import sandbox
    src = open(sandbox.__file__).read()
    assert "os.path.realpath(workspace) if os.path.isdir(workspace)" in src
    script = sandbox._probe_script("/tmp/canary", "/etc/stick/stick.env")
    assert "/etc/stick/stick.env" in script
    assert "test -r" in script


def test_a_host_that_refuses_proc_gets_a_sandbox_without_it(monkeypatch,
                                                            tmp_path):
    """A private PID namespace needs a fresh /proc, and a container can refuse
    to mount one for an unprivileged user. That one refusal is worked around
    by leaving /proc out: the namespace and the binds stay, and the command
    gets no /proc at all, which is safer than the host's."""
    calls = []

    def fake(argv, cwd, canary, inside, timeout):
        calls.append(list(argv))
        if "--proc" in argv:
            return 1, "bwrap: Can't mount proc on /newroot/proc: " \
                      "Operation not permitted", False, "unchanged"
        return 0, "", True, "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    ws = tmp_path / "ws"
    ws.mkdir()
    ok, why, detail, no_proc = sandbox.probe(str(ws), "/bin/bwrap",
                                             use_cache=False)
    assert ok is True, (why, detail)
    assert no_proc is True
    assert len(calls) == 2, calls
    assert "--proc" in calls[0] and "--proc" not in calls[1]


def test_any_other_failure_is_never_retried_without_flags(monkeypatch, tmp_path):
    """The retry is for that one refusal and nothing else: a general "try
    again with fewer flags" would turn the boundary into a suggestion."""
    calls = []

    def fake(argv, cwd, canary, inside, timeout):
        calls.append(list(argv))
        return 1, "bwrap: No permissions to creating new namespace", \
               False, "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    ws = tmp_path / "ws"
    ws.mkdir()
    ok, why, detail, no_proc = sandbox.probe(str(ws), "/bin/bwrap",
                                             use_cache=False)
    assert ok is False and no_proc is False
    # a sandbox that cannot start says so as unknown, not as a leak: the
    # reason names the sandbox as the thing that did not run, which is what
    # his box needed to hear instead of "the confinement did not hold"
    assert why in ("probe_launcher_failed", "probe_could_not_run"), (why, detail)
    assert not any("--proc" not in c for c in calls), calls


def test_the_note_is_on_every_run_that_has_no_proc(monkeypatch, tmp_path):
    """A command that fails because /proc is missing must be explained where
    it fails, not only on the first command of the day."""
    monkeypatch.setattr(shellrun, "sandbox_state", lambda: {
        "state": "passed", "reason": "", "detail": "", "no_proc": True,
        "launcher": "/bin/bwrap"})
    monkeypatch.setattr(shellrun, "shell_identity", lambda *a, **k: {
        "user": "stick-shell", "uid": 997, "gid": 997, "set": True,
        "can_drop": False, "reaches_secrets": False, "why": "",
        "effective": "stick", "runs_as_shell_user": False})
    for _ in range(2):
        with tempfile.TemporaryFile("w+") as f:
            rc, note = shellrun.run("true", str(tmp_path), 20, f,
                                    sandbox=True,
                                    data_dir=tempfile.mkdtemp())
        assert "no /proc inside" in note, note


def test_the_probe_leaves_no_canary_behind_on_any_path(monkeypatch, tmp_path):
    """The canary lives outside the sandbox by design, so nothing else will
    ever clean it up. Eight of them were found in the service's own directory
    on his box, and the next person to find one reads it as evidence."""
    import glob

    def fake(argv, cwd, canary, inside, timeout):
        assert os.path.exists(canary), "the canary must exist during the run"
        return 1, "bwrap: No permissions to creating new namespace", \
               False, "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ws = tmp_path / "ws"
    ws.mkdir()
    for _ in range(3):
        ok, _why, _d, _np = sandbox.probe(str(ws), "/bin/bwrap",
                                          use_cache=False)
        assert ok is False
    assert glob.glob(str(home / "stick-probe-outside-*")) == []
    assert glob.glob(str(tmp_path / "stick-probe-outside-*")) == []
