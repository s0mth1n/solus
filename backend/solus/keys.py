"""A provider's keys as a pool: which ones are usable right now, and why.

One config entry can hold several keys (`api_key_envs: [A, B, C]`), and
config.expand_provider_keys turns them into one entry per key - `nim`,
`nim-k2`, `nim-k3` - each its own quota account with its own cooldown, its
own failure ladder and its own parking.

These helpers only group and describe them: the pool name is the entry name
with the key suffix stripped, so a report can say "nim: 2 of 4 usable"
without knowing how the entries were built. Nothing here ever holds or
prints a key value.
"""

from __future__ import annotations

import re

# "-k2", "-k3" ... the suffix expand_provider_keys adds to the second and
# later keys of one entry.
_SUFFIX = re.compile(r"-k\d+$")


def pool_name(entry_name: str) -> str:
    """The pool an entry belongs to: "nim-k3" -> "nim"."""
    return _SUFFIX.sub("", entry_name or "")


def usable(entry_name: str, down_until: dict, parked: dict,
           now: float) -> bool:
    """Whether this key can serve right now: not parked, not cooling."""
    if (parked or {}).get(entry_name):
        return False
    return float((down_until or {}).get(entry_name, 0) or 0) <= now


def describe(providers, down_until: dict, parked: dict, now: float,
             enabled=None) -> list:
    """One row per pool: how many of its keys are usable, and the reason
    each unusable one is out. Keys are named by their entry, never by
    value."""
    pools: dict = {}
    for p in providers:
        if enabled is not None and not enabled(p):
            continue
        name = pool_name(p.name)
        row = pools.setdefault(name, {"pool": name, "keys": 0, "usable": 0,
                                      "out": []})
        row["keys"] += 1
        if usable(p.name, down_until, parked, now):
            row["usable"] += 1
            continue
        why = (parked or {}).get(p.name) or "cooling"
        if why == "cooling":
            left = int(float((down_until or {}).get(p.name, 0) or 0) - now)
            why = f"cooling {max(1, left)}s"
        row["out"].append(f"{p.name}: {why}")
    return [pools[k] for k in sorted(pools)]


def report_line(rows: list) -> str:
    """One plain line for the self-report: "nim: 2 of 4 keys usable (nim-k3:
    cooling 45s; nim-k4: parked, bad API key)"."""
    if not rows:
        return ""
    parts = []
    for r in rows:
        line = f"{r['pool']}: {r['usable']} of {r['keys']} keys usable"
        if r["out"]:
            line += " (" + "; ".join(r["out"]) + ")"
        parts.append(line)
    return "; ".join(parts)
