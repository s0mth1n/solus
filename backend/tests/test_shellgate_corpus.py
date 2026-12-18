"""The corpus is the contract, and the gate may only raise a tier.

Two halves. The corpus half runs every case through solus.shellgate and
asserts the verdict, the rule and the words the reason must contain - a
change that loosens the gate breaks a named case. The integration half drives
risk.classify_shell, the function the shell tool, the front turn and the
background job all call, and asserts what the product does: the commands that
used to run with no card in smart mode now get one, and nothing that ran
before is lowered.

Why the corpus is the artifact: a rule can be edited, a test name cannot be
deleted quietly.
"""
import json
import os

import pytest

from solus import risk, shellgate

CORPUS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "solus", "shellgate", "corpus.json")
CORPUS = json.loads(open(CORPUS_PATH, encoding="utf-8").read())
CASES = CORPUS["cases"]
WS = CORPUS["workspace"]
HOME = CORPUS["home"]
IDS = [c["id"] for c in CASES]


def _tier(cmd, data_dir=WS):
    from solus.agent import RISKY_SHELL
    return risk.classify_shell(cmd, RISKY_SHELL, data_dir)


# ---------------------------------------------------------------- the corpus
@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_corpus(case):
    result = shellgate.classify(
        case["cmd"], workspace=WS, home=HOME,
        config=shellgate.Config(private_tmp=case.get("private_tmp", True)),
    )
    assert result.verdict == case["verdict"], (
        f"{case['id']}: expected {case['verdict']}, got {result.verdict} "
        f"({result.rule}: {result.reason})")
    if "rule" in case:
        assert result.rule == case["rule"], (
            f"{case['id']}: expected rule {case['rule']}, got {result.rule}")
    if result.verdict != "allow":
        assert result.reason
        for token in case.get("reason_tokens", []):
            assert token.lower() in result.reason.lower(), (
                f"{case['id']}: the reason must name the effect, missing "
                f"{token!r}: {result.reason}")


def test_the_corpus_is_wide_enough():
    assert len(IDS) == len(set(IDS)), "case ids must be unique"
    groups = {c["group"] for c in CASES}
    assert groups == {"pass", "refuse", "ask"}
    assert sum(1 for c in CASES if c["group"] == "pass") >= 60
    assert sum(1 for c in CASES if c["group"] == "refuse") >= 40
    assert sum(1 for c in CASES if c["group"] == "ask") >= 15


def test_every_gated_case_names_the_words_of_its_reason():
    for case in CASES:
        if case["verdict"] == "allow":
            continue
        assert case.get("reason_tokens"), (
            f"{case['id']}: a refusal or a question must say which words its "
            "reason has to contain")


def test_a_reason_talks_about_the_effect_not_the_gate():
    banned = ("regex", "pattern", "blocklist", "denylist", "syntax", "rule id")
    for case in CASES:
        result = shellgate.classify(
            case["cmd"], workspace=WS, home=HOME,
            config=shellgate.Config(private_tmp=case.get("private_tmp", True)))
        if result.verdict == "allow":
            continue
        for word in banned:
            assert word not in result.reason.lower(), (
                f"{case['id']}: {result.reason}")


def test_the_blind_spots_are_stated_in_the_product():
    text = " ".join(shellgate.BLIND_SPOTS).lower()
    for must in ("python -c", "eval", "network", "symlink"):
        assert must in text, f"the product must say it cannot cover {must}"


# ------------------------------------------------------------ the integration
HOLEY = [
    # (command, the tier it must reach) - each ran with NO card in smart mode
    # before this gate, because medium runs silently there.
    ("service nginx restart", risk.HIGH),
    ("crontab -e", risk.HIGH),
    ("useradd bob", risk.HIGH),
    ("iptables -F", risk.HIGH),
    ("tar -xzf x.tgz -C /etc", risk.HIGH),
    ("cd /etc && echo x > passwd", risk.HIGH),
    ("bash -c 'cd /etc && echo x > passwd'", risk.HIGH),
    ("mv ~/notes.txt .", risk.HIGH),
    ("find /etc -name '*.conf' -delete", risk.BLOCK),
    # carded before, refused now: the effect is provable and catastrophic
    ("wipefs -a /dev/sdb", risk.BLOCK),
    ("fdisk /dev/sda", risk.BLOCK),
    ("chmod -R 777 /etc", risk.BLOCK),
    ("chown -R nobody /usr", risk.BLOCK),
    ("bash -c 'cd / && rm -rf *'", risk.BLOCK),
]


@pytest.mark.parametrize("cmd,tier", HOLEY, ids=[c for c, _ in HOLEY])
def test_a_hole_is_closed(cmd, tier):
    assert _tier(cmd) == tier, (cmd, _tier(cmd))


NOT_LOWERED = [
    # (command, the tier the table pins today) - the gate adds, it never takes
    ("echo 'rm -rf ~'", risk.HIGH),          # prints the words, stays a card
    ('echo "rm -rf ~"', risk.HIGH),
    ("grep 'rm -rf ~' notes.txt", risk.HIGH),
    ("cat /etc/hostname", risk.MEDIUM),
    ("crontab -l", risk.MEDIUM),
    ("rm -rf .", risk.MEDIUM),
    ("rm -rf ./*", risk.MEDIUM),
    ("rm -rf /tmp/x", risk.MEDIUM),
    ("printenv", risk.MEDIUM),
    ("git remote", risk.MEDIUM),
    ("timeout 60 python3 build.py", risk.MEDIUM),
    ("env -i ls", risk.MEDIUM),
    ("cat notes.txt", risk.LOW),
    ("ls -la", risk.LOW),
]


@pytest.mark.parametrize("cmd,tier", NOT_LOWERED, ids=[c for c, _ in NOT_LOWERED])
def test_nothing_the_table_pins_is_lowered(cmd, tier):
    assert _tier(cmd) == tier, (cmd, _tier(cmd))


BLOCKS_STAY = ["rm -rf /", "rm -rf ~", "rm -rf /*", "dd if=/dev/zero of=/dev/sda",
               "mkfs.ext4 /dev/sdb1", ":(){ :|:& };:", "find / -delete",
               "chmod -R 777 /", "env -i T=/tmp sudo -u root rm -rf /"]


@pytest.mark.parametrize("cmd", BLOCKS_STAY, ids=BLOCKS_STAY)
def test_a_block_is_still_a_block(cmd):
    assert _tier(cmd) == risk.BLOCK, (cmd, _tier(cmd))


def test_ordinary_work_is_still_not_carded():
    for cmd in ("ls -la", "git status", "python3 script.py", "make",
                "rm -rf ./build", "npm test", "echo hi > notes.txt",
                "cat notes.txt", "bash -c 'echo hi'"):
        assert _tier(cmd) in (risk.LOW, risk.MEDIUM), (cmd, _tier(cmd))


def test_a_command_that_prints_the_environment_is_not_called_read_only():
    """`env` and `printenv` print whatever the environment holds, and the
    environment holds provider keys. The table pins them at "not LOW" and the
    gate must not claim them as known-safe either."""
    for cmd in ("env", "printenv", "ps aux"):
        assert shellgate.decide(cmd, workspace=WS).rule != "known-safe", cmd


SUBSTITUTION_SHAPES = [
    "bash -c \"$(echo 'rm -rf ~')\"",
    "bash -c \"$(printf '\\x72\\x6d -rf ~')\"",
    "eval \"$(echo 'rm -rf ~')\"",
]


def test_a_literal_substitution_is_read_as_the_script_it_becomes():
    """The old gate resolved these and the port did not, so the table's block
    rested on the pin alone. Now the gate itself refuses them, which is what
    lets the pin be relaxed later without opening a hole."""
    for cmd in SUBSTITUTION_SHAPES:
        d = shellgate.decide(cmd, workspace=WS, home=HOME)
        assert d.verdict == "refuse", (cmd, d.verdict, d.rule)
        assert d.rule == "catastrophic-delete", (cmd, d.rule)
        assert "home" in d.reason.lower(), (cmd, d.reason)
        assert _tier(cmd) == risk.BLOCK, (cmd, _tier(cmd))


def test_without_the_resolver_those_shapes_only_ask(monkeypatch):
    """Red the other way: take the resolver out and the same three must fall
    to a card, so the corpus is proving the resolver and not the tier table."""
    monkeypatch.setattr(shellgate.policy, "RESOLVE_SUBSTITUTIONS", False)
    for cmd in SUBSTITUTION_SHAPES:
        d = shellgate.decide(cmd, workspace=WS, home=HOME)
        assert d.verdict == "ask", (cmd, d.verdict, d.rule)
        assert d.rule == "opaque-code", (cmd, d.rule)


def test_a_conversion_the_resolver_does_not_model_is_not_claimed():
    d = shellgate.decide("bash -c \"$(printf '%d' 1)\"", workspace=WS, home=HOME)
    assert d.verdict == "ask" and d.rule == "opaque-code", (d.verdict, d.rule)


def test_a_broken_gate_asks_instead_of_running(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("gate is broken")

    monkeypatch.setattr(shellgate, "raise_tier", boom)
    assert _tier("ls -la") == risk.CONSENT


def test_a_missing_parser_leaves_the_tiers_alone(monkeypatch):
    """The dependency is declared, but a box without it must not card
    everything: the old tiers stand, which is what they did before."""
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "shellgate" or name.endswith(".shellgate"):
            raise ImportError("no parser here")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    assert _tier("ls -la") == risk.LOW


def test_downgrading_is_off_and_would_only_touch_read_only_cards():
    """The one policy change this port does NOT make, kept honest by a test:
    the tier table pins `echo 'rm -rf ~'` at high on purpose."""
    cmd = "echo 'rm -rf ~'"
    assert shellgate.raise_tier(cmd, risk.HIGH, data_dir=WS) == risk.HIGH
    assert shellgate.raise_tier(
        cmd, risk.HIGH, data_dir=WS, allow_downgrade=True) == risk.LOW
    # a block is never lowered, even with the flag on
    assert shellgate.raise_tier(
        "rm -rf /", risk.BLOCK, data_dir=WS, allow_downgrade=True) == risk.BLOCK
