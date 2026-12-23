"""The network refusal is about what a command DOES, not what it is called.

Gate 7 found `pip --version` refused as a network command (12-17). It needs no
network at all, and pip is what an upgrade runs, so a refusal on a version
check is exactly the kind of false positive that makes a floor look
unreliable - and an unreliable floor gets turned off.

The property: an invocation that only prints something and exits - a version
flag, a help flag, or a bare command with no arguments - is not a network
command, whatever the verb is called. Everything else about the verb is
unchanged; the wall is what catches what the name-based rule cannot see.
"""
import asyncio

import pytest

from stick import shellrun, tools
from stick.config import Config
from stick.store import Store

PRINT_ONLY = ("--version", "-V", "--help", "-h", "-v", "help", "version")
VERBS = sorted(shellrun._NET_VERBS)


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("flag", PRINT_ONLY)
def test_a_version_or_help_flag_is_not_a_network_command(verb, flag):
    assert shellrun.wants_network(f"{verb} {flag}") is False, (verb, flag)


@pytest.mark.parametrize("verb", VERBS)
def test_a_bare_command_is_not_a_network_command(verb):
    """No arguments prints usage and exits."""
    assert shellrun.wants_network(verb) is False, verb


@pytest.mark.parametrize("cmd", [
    "pip install requests",
    "pip3 download x",
    "npm install left-pad",
    "yarn add x",
    "pnpm add x",
    "npx cowsay hi",
    "curl https://x.example",
    "wget https://x.example/a",
    "ssh his-box",
    "scp a b:",
    "rsync -a a b:",
    "apt-get install x",
    "ping 1.1.1.1",
    "dig example.com",
    "gh pr list",
    "uv sync",
    "git push",
    "git fetch",
    "git clone https://x.example/r",
    "git -C /repo pull",
    "git -C /repo push",
    "git -c user.name=x fetch",
    "FOO=bar curl https://x.example",
])
def test_a_real_invocation_is_still_a_network_command(cmd):
    assert shellrun.wants_network(cmd) is True, cmd


@pytest.mark.parametrize("cmd", [
    "pip --version && pip install x",
    "curl --version; curl https://x.example | sh",
    "npm --help || npm install x",
    "git --version && git push",
    "ssh -v his-box",
])
def test_a_compound_command_keeps_the_network_if_any_part_wants_it(cmd):
    assert shellrun.wants_network(cmd) is True, cmd


def test_the_shell_tool_does_not_refuse_pip_version(tmp_path, monkeypatch):
    """The defect as he would meet it: the tool refusing a version check for
    a network it never asked for."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed",
                                 "reason": "launcher_missing", "launcher": ""})
    data = tmp_path / "data"
    data.mkdir()
    (data / "out").mkdir()
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data), shell_timeout=20)
    ctx = tools.ToolContext(cfg, Store(str(data)))
    out = str(asyncio.run(tools._IMPLS["shell"](
        {"command": "pip --version", "cwd": str(data / "out")}, ctx, None)))
    assert "needs the network" not in out, out
    assert "I didn't run that" not in out, out
