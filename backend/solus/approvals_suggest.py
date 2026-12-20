"""Propose standing approvals from the owner's own past answers.

READ-ONLY BY CONSTRUCTION. This scans cards the owner already answered and
counts the ones he approved by their standing-approval key; it never grants
anything, never writes a rule and never opens a card. The proposal is a
sentence he can act on, and the act stays his.

The safety rules come from the peer find this is built from (mechanism find 3):
only human-approved rows count, a denied card never contributes, and a key the
owner already granted is left out rather than proposed again.

WHY THE KEY AND NOT THE COMMAND: `shell_action_key` is the same function the
approval card uses to decide whether a command may be remembered, so a proposal
can only ever name something the card would already have offered to remember.
Counting raw command strings would propose globs the card itself refuses.
"""
import json

MIN_COUNT = 2
SAMPLE_CHARS = 120


def propose(store, min_count: int = MIN_COUNT, limit: int = 10) -> list:
    """[{key, count, sample}] ranked by how often he approved it.

    Empty when nothing qualifies - which is the honest answer, not a failure.
    """
    counts = {}
    for row in store.db.execute(
            "SELECT card, status, choice FROM approvals").fetchall():
        card, status, choice = row[0], row[1], row[2]
        if (status or "") != "approved":
            continue
        if (choice or "").strip().lower().startswith("deny"):
            continue
        try:
            got = json.loads(card or "{}")
        except ValueError:
            continue
        key = str(got.get("action_key") or "").strip()
        if not key:
            continue
        entry = counts.setdefault(
            key, {"key": key, "count": 0,
                  "sample": str(got.get("text") or "").strip()[:SAMPLE_CHARS]})
        entry["count"] += 1
    granted = set(store.rules() or [])
    out = [e for k, e in counts.items()
           if k not in granted and e["count"] >= max(1, int(min_count))]
    out.sort(key=lambda e: (-e["count"], e["key"]))
    return out[:max(0, int(limit))]


def render(proposals: list) -> str:
    """What the owner reads. Says what it did not do, so nobody reads it as a change."""
    if not proposals:
        return ("Nothing to propose: no key has been approved often enough, and "
                "this changes nothing.")
    lines = ["Standing approvals you have already given, by how often:",
             ""]
    for p in proposals:
        lines.append("  %-28s approved %d time%s  e.g. %s"
                     % (p["key"], p["count"],
                        "" if p["count"] == 1 else "s", p["sample"]))
    lines.append("")
    lines.append("Nothing has been granted: this is a list, and saying yes to one "
                 "is a separate act.")
    return "\n".join(lines)
