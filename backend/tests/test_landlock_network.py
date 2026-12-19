"""The network half of the wall: a command cannot reach out, whatever it looks like.

The gap this closes is not `curl` - the floor refuses a network verb by name.
It is a command that reaches the network WITHOUT looking like one: a python
one-liner opening a socket, a host built at run time from character codes.
Measured on a no-wall box before this: both connected.

landlock's network support is TCP only (ABI 4, BIND_TCP and CONNECT_TCP), and
this file measures the two limits rather than claiming them: a UDP sendto is
still possible and a local bind still works.
"""
import asyncio
import os
import tempfile
import socket

import pytest

from solus import landlock, shellrun, tools
from solus.config import Config
from solus.store import Store


def _app(tmp_path, monkeypatch):
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed",
                                 "reason": "launcher_missing", "launcher": ""})
    data = tmp_path / "data"
    data.mkdir()
    (data / "out").mkdir()
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data), shell_timeout=30)
    return cfg, tools.ToolContext(cfg, Store(str(data))), data


def _shell(ctx, command, cwd):
    return str(asyncio.run(tools._IMPLS["shell"](
        {"command": command, "cwd": str(cwd)}, ctx, None)))


# THE MARKER IS BUILT AT RUN TIME (main 12-19): python 3.13 prints the source
# line of a `-c` program in its traceback, so a refused connect echoed
# "print('CONNECTED')" back and `"CONNECTED" not in out` went red on a
# command that never connected. Only a connect that succeeded prints the word.
def _built(text):
    return "".join("chr(%d)+" % ord(c) for c in text)[:-1]


@pytest.fixture
def wall():
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    if st["abi"] < landlock.NET_ABI:
        pytest.skip(f"no landlock network support at ABI {st['abi']}")
    return st


def test_a_socket_the_floor_cannot_see_is_refused_by_the_kernel(
        tmp_path, monkeypatch, wall):
    """python3 -c is not a network verb, so the floor lets it through."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, 'python3 -c "import socket; '
                      'socket.create_connection((\'1.1.1.1\',80),timeout=3); '
                      'print(\'CONN\'+\'ECTED\')"', data / "out")
    assert "CONNECTED" not in out, out
    assert "Permission denied" in out, out


def test_a_host_built_at_run_time_is_refused_too(tmp_path, monkeypatch, wall):
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, 'python3 -c "import socket; '
                      'socket.create_connection((' + _built("1.1.1.1") +
                  ',80),timeout=3); print(\'CONN\'+\'ECTED\')"', data / "out")
    assert "CONNECTED" not in out, out
    assert "Permission denied" in out, out


def test_the_flag_is_what_decides_it(tmp_path, monkeypatch, wall):
    """The wall denies TCP only when the caller says so, because that follows
    the approval the network rule already asked for: an approved call is not
    denied by the wall it was approved through. Driven through shellrun.run
    directly, since the tool's own rule refuses an unapproved network command
    before the wall is reached - which is the order this branch keeps."""
    import tempfile
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    cmd = ('python3 -c "import socket; '
           's=socket.create_connection((\'127.0.0.1\',' + str(port) +
           '),timeout=3); print(\'CONN\'+\'ECTED\')"')
    work = tmp_path / "work"
    work.mkdir()
    rules = landlock.allow_list(None, str(work))
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed",
                                 "reason": "launcher_missing", "launcher": ""})

    def run(**kw):
        with tempfile.TemporaryFile() as f:
            rc, note = shellrun.run(cmd, str(work), 20, f, sandbox=True,
                                    data_dir=tempfile.mkdtemp(),
                                    landlock_allow=rules, **kw)
            f.seek(0)
            return rc, note, f.read().decode()

    try:
        rc, note, out = run(landlock_deny_network=True)
        assert "CONNECTED" not in out, out
        assert "Permission denied" in out, out
        rc2, note2, out2 = run(landlock_deny_network=False)
        assert "CONNECTED" in out2, out2
    finally:
        srv.close()


def test_the_note_says_what_happened_to_tcp_and_to_udp(tmp_path, monkeypatch,
                                                       wall):
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, "echo hi", data / "out")
    assert "denies its TCP connects" in out, out
    assert "UDP is not covered" in out, out


def test_the_floor_still_refuses_a_network_verb_first(tmp_path, monkeypatch,
                                                      wall):
    """The floor is the fallback and it has the better sentence: it names the
    approval. The wall is what catches what the floor cannot see."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, "curl -s https://example.com", data / "out")
    assert "I didn't run that" in out, out
    assert "network" in out, out


def test_udp_and_bind_are_measured_not_claimed(wall):
    """The two limits, from the box rather than from a comment: landlock has
    no UDP rule, and bind is not handled, so a local server still works."""
    got = landlock.proof_network(["1.1.1.1:80"])
    assert got["ruleset"] == "ok", got
    assert str(got["tcp"]["1.1.1.1:80"]).startswith("denied"), got
    assert str(got["tcp"]["1.1.1.1:80 (built host)"]).startswith("denied"), got
    assert got["udp"].startswith("SENT"), got
    assert got["bind"].startswith("BOUND"), got


def test_an_old_abi_is_told_rather_than_given_less(tmp_path, monkeypatch):
    """A caller that asked for the network to be denied and gets a filesystem
    wall instead has been given less than it asked for.

    IN A FORKED CHILD, because restrict() is irreversible: an earlier version
    of this test called it in the pytest process, and with the guard removed
    it walled pytest itself - the run then died scanning its own temp folder
    instead of failing the one test. A red proof that crashes the runner is
    not a red proof."""
    import json
    monkeypatch.setattr(landlock, "abi", lambda: 3)
    rules = landlock.allow_list(None, str(tmp_path))
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r)
            why = landlock.restrict(rules, deny_network=True)
            os.write(w, json.dumps({"why": why}).encode())
        finally:
            os._exit(0)
    os.close(w)
    raw = b""
    while True:
        chunk = os.read(r, 65536)
        if not chunk:
            break
        raw += chunk
    os.close(r)
    os.waitpid(pid, 0)
    why = json.loads(raw.decode() or "{}").get("why", "")
    assert "no network support" in why, why
