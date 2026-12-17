"""A network command behind a wrapper is still a network command (12-17).

shellrun.wants_network() read the FIRST token of each segment as the verb, so
every spelling below was read as a verb named nohup / timeout / env / command /
sudo / xargs and cleared. Measured through unconfined.refusal() with
unconfined_refuse set and no wall: all of the WRAPPED list ran. That is the
branch the floor exists for - bubblewrap absent or its probe failing, landlock
withholding no network - so on that box a wrapped curl reached the network.

The peel is mcpshape.command_after_wrappers(), the argv walk that module already
did for the MCP spawn check (ported from Hermes, hermes_cli/mcp_security.py).
Two wrappers came with this fix that our table did not carry: xargs and flock,
which run the words after their own arguments.

The same file covers the next layer out (12-17): a carrier's argument is CODE,
so `sh -c 'curl -s x'`, `bash -lc 'wget x'`, `eval curl -s x` and
`su -c 'curl -s x'` ran a network command while the words of the command line
said "a shell and a string". Those cleared before the carrier projection, and
they are refused now.

A separator inside quotes is data too (12-17): `echo 'use; curl later'` prints
a sentence, and the splitter read the half after the semicolon as a command
named curl. Only an unquoted ; & | or newline ends a segment now.

The CLEAR list is the other half of the claim: a word that merely MENTIONS a
network tool is not one, and a wrapper that names a program without running it
(`command -v curl`) is not one either.
"""
import shlex
from types import SimpleNamespace

import pytest

from solus import shellrun, unconfined

# Every line here ran before this change. Each is one spelling of "the verb is
# not the first word".
WRAPPED = [
    "nohup curl -s https://x.example",
    "command curl -s https://x.example",
    "timeout 5 curl -s https://x.example",
    "timeout -s KILL 5 curl -s https://x.example",
    "env curl -s https://x.example",
    "env A=1 curl -s https://x.example",
    "env -i curl -s https://x.example",
    "env -u FOO curl -s https://x.example",
    "sudo curl -s https://x.example",
    "sudo -u root curl -s https://x.example",
    "sudo --user=root curl -s https://x.example",
    "doas curl -s https://x.example",
    "setsid curl -s https://x.example",
    "exec curl -s https://x.example",
    "nice -n 5 curl -s https://x.example",
    "time -p curl -s https://x.example",
    "stdbuf -oL curl -s https://x.example",
    "ionice -c2 curl -s https://x.example",
    "xargs curl -s https://x.example",
    "xargs -n 1 wget https://x.example",
    "flock /tmp/l.lock curl -s https://x.example",
    "flock -w 5 /tmp/l.lock wget https://x.example",
    "sudo nohup timeout 5 curl -s https://x.example",
    "busybox wget https://x.example",
    # the two a table lookup misses when it only strips leading tokens
    '"nohup" curl -s https://x.example',
    "no\\hup curl -s https://x.example",
    # a word break the shell applies after tokenising
    "curl$IFS -s https://x.example",
    "curl${IFS}-s https://x.example",
    # env's own split string is a command line
    "env -S 'curl -s https://x.example'",
    "env --split-string 'wget https://x.example'",
    # a redirection before the verb runs the verb
    "2>/dev/null curl -s https://x.example",
    ">/dev/null curl -s https://x.example",
    # the same wrappers in front of git, where the subcommand decides
    "nohup git push origin main",
    "env -i git fetch origin",
]

# A shell keyword or an opening bracket sits in command position without being
# the command. These ran before the same fix: the segment split left "then" or
# "(curl" as the first word.
SHELL_POSITION = [
    "if true; then curl -s https://x.example; fi",
    "if true; then wget https://x.example; else curl -s https://x.example; fi",
    "while true; do wget https://x.example; done",
    "! curl -s https://x.example",
    "(curl -s https://x.example)",
    "{ curl -s https://x.example; }",
    "cd /tmp && nohup curl -s https://x.example",
    "nohup curl -s https://x.example 2>&1 &",
]

# A carrier's argument is code, not an argument: `sh -c 'curl -s x'` runs curl
# and the words of the command line are a shell and a string. Each of these
# cleared before the carrier projection.
CARRIED = [
    'sh -c "curl -s https://x.example"',
    "bash -c 'wget https://x.example'",
    '/bin/sh -c "curl -s https://x.example"',
    'sh -lc "curl -s https://x.example"',
    'bash -c -o nounset "curl -s https://x.example"',
    'sudo sh -c "curl -s https://x.example"',
    'env -i bash -c "wget https://x.example"',
    'nohup bash -c "curl -s https://x.example"',
    'busybox sh -c "curl -s https://x.example"',
    'eval curl -s https://x.example',
    'eval "curl -s https://x.example"',
    "su -c 'curl -s https://x.example' root",
    "runuser -u root -c 'wget https://x.example'",
    # the carrier plus the wrapper, and the carrier plus the keyword
    'sh -c "nohup curl -s https://x.example"',
    'sh -c "if true; then curl -s https://x.example; fi"',
    # a carrier inside a carrier, quoted so it is one payload
    """sh -c 'sh -c "curl -s https://x.example"'""",
]

# A carrier that runs no network tool stays clear. A shell running a python
# script is not a network command, and neither is a string that names one.
CARRIED_CLEAR = [
    'sh -c "python3 a.py"',
    "bash -c 'echo curl'",
    'eval "ls -la"',
    'sh -lc "git status"',
    'sh -c "grep -rn wget ."',
    'bash -c "pip --version"',
]


@pytest.mark.parametrize("cmd", CARRIED)
def test_code_a_carrier_runs_is_classified_as_a_command(cmd):
    assert shellrun.wants_network(cmd) is True


@pytest.mark.parametrize("cmd", CARRIED_CLEAR)
def test_a_carrier_running_no_network_tool_stays_clear(cmd):
    assert shellrun.wants_network(cmd) is False


@pytest.mark.parametrize("cmd", CARRIED)
def test_the_floor_refuses_the_carrier_spellings(cmd, tmp_path):
    cfg = SimpleNamespace(unconfined_refuse=True, data_dir=str(tmp_path),
                          deny_paths=[])
    assert unconfined.refusal(cmd, cfg, confined=False)


def _nested(hops: int, inner: str = "curl -s https://x.example") -> str:
    """`sh -c '<inner>'` nested *hops* deep, quoted so each level is one payload.

    shlex.quote, not a bare quote character: past two levels the payload holds
    both kinds of quote and a hand-wrapped string closes early, which makes the
    carrier read as clear for a reason that has nothing to do with the bound.
    """
    for _ in range(hops):
        inner = "sh -c " + shlex.quote(inner)
    return inner


def test_a_carrier_two_hops_deep_is_still_read():
    assert shellrun.wants_network(_nested(2)) is True


def test_a_carrier_past_the_depth_bound_is_refused_not_cleared():
    """Code we stopped reading is code we cannot clear, so the answer is refuse.

    The bound is _MAX_CARRIER_DEPTH hops. Past it the honest and the hidden
    command get the same answer, which is the safe direction and is why the
    bound is small and written down.
    """
    assert shellrun.wants_network(_nested(shellrun._MAX_CARRIER_DEPTH + 2)) is True
    # and an honest command at the same depth is refused too, for the same reason
    assert shellrun.wants_network(
        _nested(shellrun._MAX_CARRIER_DEPTH + 2, "python3 a.py")) is True


# Words that name a network tool without being one, or a wrapper that runs no
# program. These must stay clear, or the floor refuses honest work and people
# route around it.
CLEAR = [
    "python3 a.py | grep x",
    "git status",
    "git commit -m 'curl is a network tool'",
    "echo curl",
    "grep -rn wget .",
    "ls | wc -l",
    "command -v curl",
    "command -V wget",
    "nohup python3 a.py",
    "timeout 5 python3 -m pytest tests/test_risk.py",
    "nice -n 5 python3 a.py",
    "env -S 'python3 -m pytest'",
    "pip --version",
    "git -c user.name=x log",
]


@pytest.mark.parametrize("cmd", WRAPPED)
def test_a_wrapped_network_command_wants_the_network(cmd):
    assert shellrun.wants_network(cmd) is True


@pytest.mark.parametrize("cmd", SHELL_POSITION)
def test_a_keyword_in_command_position_does_not_hide_the_verb(cmd):
    assert shellrun.wants_network(cmd) is True


@pytest.mark.parametrize("cmd", SHELL_POSITION)
def test_the_floor_refuses_the_keyword_spellings_too(cmd, tmp_path):
    cfg = SimpleNamespace(unconfined_refuse=True, data_dir=str(tmp_path),
                          deny_paths=[])
    assert unconfined.refusal(cmd, cfg, confined=False)


@pytest.mark.parametrize("cmd", CLEAR)
def test_a_command_that_only_names_a_network_tool_does_not(cmd):
    assert shellrun.wants_network(cmd) is False


@pytest.mark.parametrize("cmd", WRAPPED)
def test_the_floor_refuses_them_with_no_wall(cmd, tmp_path):
    """The end the caller sees: no wall, so the floor is the only layer."""
    cfg = SimpleNamespace(unconfined_refuse=True, data_dir=str(tmp_path),
                          deny_paths=[])
    assert unconfined.refusal(cmd, cfg, confined=False)


# Refused before this change, for reasons that are not the verb (the /proc arm,
# the literal path, the quoted form the split already resolved). They stay
# refused, so the peel has not traded one hole for another.
STILL_REFUSED = [
    "cat /proc/1/environ",
    "$'\\x63at' /proc/1/environ",
    'sh -c "cat /proc/1/environ"',
    "nohup cat /proc/1/environ",
    "python3 -c \"print(open('/proc/1/environ').read())\"",
    "env | grep -i key",
    "curl -s https://x.example",
    "/usr/bin/curl -s https://x.example",
    "c\\url -s https://x.example",
    "'curl' -s https://x.example",
    "echo a | curl -s https://x.example",
]


@pytest.mark.parametrize("cmd", STILL_REFUSED)
def test_what_was_refused_is_still_refused(cmd, tmp_path):
    cfg = SimpleNamespace(unconfined_refuse=True, data_dir=str(tmp_path),
                          deny_paths=[])
    assert unconfined.refusal(cmd, cfg, confined=False)


# A separator inside quotes is data, not a separator (12-17). The splitter cut
# on ; & | and newline wherever it found them, so `echo 'use; curl later'` read
# as a command named curl. Every line here was refused before the quote-aware
# split, and none of them runs a network command.
QUOTED_DATA_CLEAR = [
    "echo 'use; curl later'",
    'echo "use; curl later"',
    "echo 'a & wget b'",
    'echo "a | curl b"',
    "printf '%s\\n' 'x; wget y'",
    """sh -c "echo 'a; curl is a tool'" """,
    "git commit -m 'fix; curl later'",
    "echo $'a; curl b'",
    """python3 -c "print('a; curl')" """,
    'grep -rn "curl; wget" .',
]

# The other direction, which is the one that matters more: a REAL separator is
# still a separator, including on a line that also carries a quoted one.
SEPARATOR_REFUSED = [
    "echo ok; curl -s https://x.example",
    "echo ok && curl -s https://x.example",
    "echo ok || wget https://x.example",
    "echo ok | curl -s https://x.example",
    "true & curl -s https://x.example",
    "echo 'quoted; semicolon' ; curl -s https://x.example",
    'echo "a; b" && wget https://x.example',
    "printf 'x; y' > f; curl -s https://x.example",
    "echo $'a; b'; curl -s https://x.example",
    "echo a\ncurl -s https://x.example",
]


@pytest.mark.parametrize("cmd", QUOTED_DATA_CLEAR)
def test_a_separator_inside_quotes_is_data(cmd):
    assert shellrun.wants_network(cmd) is False


@pytest.mark.parametrize("cmd", SEPARATOR_REFUSED)
def test_a_real_separator_still_separates(cmd):
    assert shellrun.wants_network(cmd) is True


@pytest.mark.parametrize("cmd", SEPARATOR_REFUSED)
def test_the_floor_refuses_every_real_separator_form(cmd, tmp_path):
    cfg = SimpleNamespace(unconfined_refuse=True, data_dir=str(tmp_path),
                          deny_paths=[])
    assert unconfined.refusal(cmd, cfg, confined=False)


def test_a_wrapper_that_runs_nothing_classifies_nothing():
    """`command -v curl` and `env -S 'curl'` with no payload run no program.

    The peel reports "nothing runs" as an index past the end, and the caller
    must not read the last word it happened to touch as the verb.
    """
    from solus import mcpshape

    assert mcpshape.command_after_wrappers(["command", "-v", "curl"]) == 3
    assert mcpshape.command_after_wrappers(["curl", "-s", "https://x"]) == 0
    assert mcpshape.command_after_wrappers(["sudo", "nohup", "curl"]) == 2
