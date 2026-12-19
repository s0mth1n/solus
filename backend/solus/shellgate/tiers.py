"""Where the parse-tree gate meets the tiers risk.py already uses.

One rule: this layer may RAISE a tier, never lower one. It reads a command the
regexes and the bounded lexer could not decide, and it answers with the effect;
if the effect is catastrophic it says block, if it is a change to the machine
or a write outside the folder it says high, and if the command's structure
cannot be read it says consent (carded, and never remembered - the rule
risk.cannot_see already follows).

Lowering is deliberately not wired: the tier table pins `echo 'rm -rf ~'` at
high ("stays a card and never a refusal", tests/test_risk.py), and a gate that
removes a card the product means to show would be a policy change made by a
port. `allow_downgrade=True` exists for that change if the owner ever asks for
it, and nothing passes it today.
"""

from __future__ import annotations

from .policy import Config, classify
from .rails import ASK, REFUSE

__all__ = ["BLOCK_RULES", "CONSENT_RULES", "decide", "explain", "raise_tier", "tier_for"]

# The effects that are catastrophic and provable, so a card would be the
# product offering him a catastrophe and calling it a choice.
BLOCK_RULES = frozenset(
    {"catastrophic-delete", "raw-disk-op", "fork-bomb", "permission-change",
     # a machine shutdown stops everything on the box, this agent included,
     # and cannot be undone from the command that did it (12-19)
     "system-power"}
)

# Asked, and never remembered: nobody read what this runs.
CONSENT_RULES = frozenset(
    {
        "opaque-code",
        "dynamic-command",
        "parse-error",
        "command-runner",
        "outside-script",
        "unknown-target",
        "find-delete",
        "sensitive-read",
    }
)

_SEVERITY = {"low": 0, "medium": 1, "high": 2, "consent": 2, "block": 3}


def decide(command: str, workspace: str, home: str | None = None,
           private_tmp: bool = True):
    """The gate's own answer, before it is put on a tier."""
    return classify(
        command,
        workspace=workspace,
        home=home,
        config=Config(private_tmp=private_tmp),
    )


def tier_for(decision) -> str:
    """The tier this decision argues for, or "" when it has no opinion."""
    if decision.verdict == REFUSE:
        return "block" if decision.rule in BLOCK_RULES else "high"
    if decision.verdict == ASK:
        return "consent" if decision.rule in CONSENT_RULES else "high"
    return ""


def raise_tier(command: str, old: str, *, data_dir: str,
               projected: str = "", home: str | None = None,
               private_tmp: bool = True, allow_downgrade: bool = False) -> str:
    """The tier after the gate has read the command.

    ``projected`` is the shellshape view risk.py already scored: a second
    reading of the same command, so an escape spelling one layer folds is not
    missed by the other. A gate that cannot answer asks, because a broken rule
    must never be a command that runs.
    """
    best = old or "medium"
    for text in {command or "", projected or ""}:
        if not text:
            continue
        try:
            decision = decide(
                text, workspace=data_dir, home=home, private_tmp=private_tmp
            )
        except Exception:  # noqa: BLE001 - a gate that cannot answer asks
            return "consent"
        if (
            allow_downgrade
            and decision.verdict == "allow"
            and decision.rule == "known-safe"
            and best in ("high", "consent")
        ):
            best = "low"
            continue
        new = tier_for(decision)
        if not new:
            continue
        if _SEVERITY.get(new, 2) > _SEVERITY.get(best, 2):
            best = new
    return best


def explain(command: str, *, data_dir: str, home: str | None = None,
            private_tmp: bool = True) -> str:
    """One plain sentence about the effect, or "" when there is nothing to say."""
    decision = decide(
        command, workspace=data_dir, home=home, private_tmp=private_tmp
    )
    if decision.verdict == "allow":
        return ""
    return decision.reason
