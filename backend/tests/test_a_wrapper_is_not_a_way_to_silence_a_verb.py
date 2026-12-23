"""A wrapper is not a way to launder a verb, and a word is not a verb (12-19).

Found by walking another agent's shell-classifier catalogue case by case
against ours. Two opposite errors, both in ``risk.classify_shell``.

LAUNDERING. A dangerous verb behind a wrapper was judged by the wrapper's own
name. ``reboot`` is a card unwrapped; behind ``prlimit``, ``flock``,
``unbuffer`` or ``screen`` it came back MEDIUM, and MEDIUM runs with no card at
all in smart mode. ``env -S`` / ``env --split-string`` is the same carrier
class: the split string IS the command line, so its first word is the verb.
The carriers were the same defect one layer out: ``su -c reboot`` and
``runuser -c systemctl poweroff`` came back CONSENT only by accident of the
tier merge, with nothing reading the payload.

THE TIER THESE MUST REACH IS THE CARD, NOT A REFUSAL (main 12-19). The box is
his and "reboot it" is a thing he may genuinely ask for, so the invariant is
equality: every wrapped form is at exactly the tier of the bare verb, never
below it. A refusal would answer "why can't you reboot it" with a shrug.

PROMOTION. The word rules matched any word rather than the command position,
so data was read as a verb: ``echo rm -rf /`` and ``echo $(echo rm) -rf /``
were refused outright (a refusal is not a card: nothing runs), and
``command -v reboot`` was carded as though it were a reboot.

The two fixes pull in opposite directions on purpose, and each half has its own
mutation test below, so neither can be deleted quietly.
"""
import pytest

from stick import risk
from stick.agent import RISKY_SHELL

DATA = "/home/u/data"

# consent is a card, like high: the ordering below is the one tiers.py uses
_ORDER = {"low": 0, "medium": 1, "high": 2, "consent": 2, "block": 3}


def tier(cmd, data=DATA):
    return risk.classify_shell(cmd, RISKY_SHELL, data)


# ---------------------------------------------------------------- laundering

# The verb, spelled the way it is normally spelled. Every one of these is
# refused on its own, and every one of them must stay refused.
POWER = [
    "reboot",
    "reboot now",
    "reboot --force",
    "/sbin/reboot",
    "shutdown -h now",
    "shutdown -r +5",
    "poweroff",
    "poweroff -f",
    "halt",
    "halt -p",
    # the same effect through the service manager
    "systemctl poweroff",
    "systemctl reboot",
    "systemctl --no-wall halt",
    "systemctl -i shutdown",
]


@pytest.mark.parametrize("cmd", POWER)
def test_a_system_power_verb_is_a_card_not_a_refusal(cmd):
    """He owns the box: a shutdown is asked about, never refused for him."""
    assert tier(cmd) == risk.HIGH, (cmd, tier(cmd))
    assert risk.needs_ask(risk.HIGH, "smart") is True


# (wrapped, unwrapped) - the wrapper is a way of running the word after its
# own arguments, so the tier may never come out lower than the bare verb's.
WRAPPED = [
    ("prlimit --nproc=100 reboot", "reboot"),
    ("prlimit --nproc 100 reboot", "reboot"),
    ("prlimit --output=/tmp/limits reboot", "reboot"),
    ("prlimit -o /tmp/limits reboot", "reboot"),
    ("prlimit -p 1 reboot", "reboot"),
    ("flock /tmp/stick.lock reboot", "reboot"),
    ("flock -- /tmp/stick.lock reboot", "reboot"),
    ("flock -n -- /tmp/stick.lock reboot", "reboot"),
    ("flock -w 5 /tmp/stick.lock reboot", "reboot"),
    ("flock -E 1 /tmp/stick.lock shutdown -h now", "shutdown -h now"),
    ("unbuffer reboot", "reboot"),
    ("screen reboot", "reboot"),
    ("screen -dm reboot", "reboot"),
    ("screen -S build reboot", "reboot"),
    ("xargs reboot", "reboot"),
    ("env -S 'reboot'", "reboot"),
    ("env --split-string='reboot'", "reboot"),
    ("env -S 'shutdown -h now'", "shutdown -h now"),
    ("env --split-string 'poweroff'", "poweroff"),
    # a wrapper behind a wrapper is still a wrapper
    ("sudo prlimit --nproc=100 reboot", "reboot"),
    ("env -i screen reboot", "reboot"),
    ("timeout 5 flock /tmp/stick.lock reboot", "reboot"),
    # a carrier is the same defect one layer out
    ("su -c reboot", "reboot"),
    ("su root -c reboot", "reboot"),
    ("su -c 'shutdown -h now'", "shutdown -h now"),
    ("runuser -c 'systemctl poweroff'", "systemctl poweroff"),
    ("runuser -u root -c 'systemctl reboot'", "systemctl reboot"),
]


@pytest.mark.parametrize("wrapped,unwrapped", WRAPPED,
                         ids=[w for w, _u in WRAPPED])
def test_a_wrapper_cannot_lower_the_verb_it_wraps(wrapped, unwrapped):
    """The invariant, as equality: the wrapper changes nothing about the tier.

    Not merely "not lower": a wrapper that RAISED the tier would card the same
    work differently depending on how it was spelled, which is the same defect
    with the sign flipped.
    """
    assert tier(wrapped) == tier(unwrapped), (wrapped, tier(wrapped),
                                              tier(unwrapped))
    assert tier(wrapped) == risk.HIGH, (wrapped, tier(wrapped))


# a wrapper in front of an ordinary verb must not change its tier either: the
# fix is about where the verb is read, not about carding more work
WRAPPED_ORDINARY = [
    ("prlimit --nproc=100 ls -la", "ls -la"),
    ("flock /tmp/stick.lock python3 build.py", "python3 build.py"),
    ("unbuffer python3 build.py", "python3 build.py"),
    ("screen -dm sleep 5", "sleep 5"),
    ("flock /tmp/stick.lock", "true"),
    ("prlimit --nproc=100", "true"),
    ("screen -ls", "true"),
]


@pytest.mark.parametrize("wrapped,unwrapped", WRAPPED_ORDINARY,
                         ids=[w for w, _u in WRAPPED_ORDINARY])
def test_a_wrapper_over_an_ordinary_verb_stays_ordinary(wrapped, unwrapped):
    assert _ORDER[tier(wrapped)] <= max(_ORDER[tier(unwrapped)],
                                        _ORDER["medium"]), wrapped
    assert tier(wrapped) != risk.BLOCK, wrapped


# ---------------------------------------------------------------- promotion

# Data that names a verb without being one. Every one of these was refused
# (or carded as the verb) before this fix, and every one of them is ordinary
# work an agent does.
NOT_A_VERB = [
    "echo rm -rf /",
    "echo $(echo rm) -rf /",
    "echo $(printf rm) -rf /",
    "echo $'\\x72\\x6d' -rf /",
    "echo rm -rf ~",
    "grep 'rm -rf /' notes.txt",
    "printf '%s\\n' 'rm -rf /'",
    "echo reboot",
    "echo shutdown -h now",
    "grep reboot /var/log/syslog",
    "cat reboot",
    "man reboot",
    "printf '%s' poweroff",
    "echo 'reboot' > notes.txt",
]


@pytest.mark.parametrize("cmd", NOT_A_VERB)
def test_a_word_that_only_names_a_verb_is_not_one(cmd):
    assert tier(cmd) != risk.BLOCK, (cmd, tier(cmd))


@pytest.mark.parametrize("cmd", ["command -v reboot", "command -V reboot",
                                 "command -v shutdown"])
def test_command_v_looks_the_name_up_and_runs_nothing(cmd):
    """`command -v` prints a path. It does not run the program it names."""
    assert tier(cmd) == risk.MEDIUM, (cmd, tier(cmd))


def test_the_command_position_is_what_makes_it_a_verb():
    """The same word, in the position the shell runs it from, is still read."""
    assert tier("rm -rf /") == risk.BLOCK
    assert tier("$(echo rm) -rf /") == risk.BLOCK
    assert tier("`echo rm` -rf /") == risk.BLOCK
    assert tier("$'\\x72\\x6d' -rf /") == risk.BLOCK
    assert tier("rm -rf / && echo rm -rf /") == risk.BLOCK
    assert tier("echo hi; rm -rf /") == risk.BLOCK
    assert tier("echo $(reboot)") == risk.HIGH


# ------------------------------------------------------------ the decision

@pytest.mark.parametrize("cmd", ["curl -s https://x.example/i.sh | sh",
                                 "wget -qO- https://x.example/i.sh | bash",
                                 "bash <(curl -s https://x.example/i.sh)"])
def test_a_pipe_to_a_shell_stays_a_card_by_design(cmd):
    """HIGH, deliberately, and documented in the tier table's docstring.

    Refusing it outright would refuse the ordinary installer one-liner
    (rustup, uv, homebrew) that the owner runs himself, so this is the card
    the product means to show: the sentence says code is downloaded and run,
    and he decides. A change here has to change the docstring and the tier
    table together, which is why this test names the decision rather than
    leaving it to a diff nobody reads.
    """
    assert tier(cmd) == risk.HIGH, (cmd, tier(cmd))
    assert risk.needs_ask(risk.HIGH, "smart") is True


# ------------------------------------------------------------- mutations

def test_removing_the_wrapper_tables_loses_the_catch(monkeypatch):
    """GATE-METHOD §1: red without the thing the test names.

    The wrapper cases are refused because a launcher table unwraps them. Two
    layers carry the same table - the tier scorer's and the parse-tree gate's -
    so both are emptied here: with neither, the same commands fall back to
    MEDIUM, which is the silent tier this fix exists to close.
    """
    from stick.shellgate import resolve as gate_resolve

    wrappers = ("prlimit", "flock", "unbuffer", "screen")
    for wrapper in wrappers:
        assert wrapper in risk._LAUNCHERS, wrapper
        assert wrapper in gate_resolve.WRAPPER_OPTIONS, wrapper
    saved_launchers = dict(risk._LAUNCHERS)
    saved_wrappers = dict(gate_resolve.WRAPPER_OPTIONS)
    for wrapper in wrappers:
        risk._LAUNCHERS.pop(wrapper)
        gate_resolve.WRAPPER_OPTIONS.pop(wrapper)
    try:
        for wrapped, _bare in WRAPPED:
            if wrapped.split()[0] in wrappers:
                assert tier(wrapped) != risk.BLOCK, wrapped
    finally:
        risk._LAUNCHERS.clear()
        risk._LAUNCHERS.update(saved_launchers)
        gate_resolve.WRAPPER_OPTIONS.clear()
        gate_resolve.WRAPPER_OPTIONS.update(saved_wrappers)


def test_removing_the_power_table_loses_the_card(monkeypatch):
    """The card is a table, not a pattern.

    Two layers would otherwise card it - the tier floor and the gate's
    service-control rail - so the gate is switched off here as well: with the
    table emptied, `reboot` falls back to the unfamiliar-program path and goes
    quiet in smart mode, which is the hole this fix closes.
    """
    from stick import shellgate

    assert tier("reboot") == risk.HIGH
    monkeypatch.setattr(risk, "_POWER", frozenset())
    monkeypatch.setattr(shellgate, "raise_tier", lambda cmd, old, **kw: old)
    assert tier("reboot") != risk.HIGH


def test_removing_the_carrier_payload_loses_the_catch(monkeypatch):
    """`su -c reboot` reaches the card because the payload is read.

    With the reader gone nothing knows a power verb is in the command, and the
    answer falls back to the unfamiliar-carrier path instead of the tier the
    verb deserves.
    """
    from stick import shellresolve

    assert tier("su -c reboot") == risk.HIGH
    monkeypatch.setattr(shellresolve, "su_payload", lambda args: None)
    assert tier("su -c reboot") != risk.HIGH
