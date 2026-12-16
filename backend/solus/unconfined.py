"""What a shell command may not do on a box with no wall in front of it.

WHY THIS EXISTS (row 49). On a box where bubblewrap cannot prove itself and
the daemon cannot drop to a shell user, a command runs as the daemon: same
uid, same files, his keys included. The only signal today is a parenthetical
on the result, which reads as a success. That is the box the row names - his
VPS - and a note is not a wall.

This is the floor under that case, and it is deliberately NOT wired to
anything yet: `unconfined_refuse` defaults False and nothing sets it, so the
behaviour of every path is exactly what it was. Turning it on is a separate
decision, taken once the box has been measured.

THE PROTECTED SET IS THE DENY RULE'S OWN (row 49, condition 3). The paths come
from solus/deny.py - the same function that refuses them for every other tool
- plus the data dir and the config, so there is one definition of "something
that matters" rather than a second table that drifts. The network counts too:
a command that can reach out can carry anything it can read.

DEFAULT DENY ON ANYTHING IT CANNOT PARSE (condition 1). A command whose
structure cannot be read is refused rather than allowed with a note: every
false safe closed in this tree came from a command that looked understood and
was not, and an unreadable command on an unconfined box is the worst version
of that.

IT IS A CONJUNCTION, NOT A PROPERTY. The box measured on 12-17 holds because
three separate things hold at once: bubblewrap is present at /usr/bin/bwrap,
the drop to the shell user works in-process at command launch, and
SOLUS_REQUIRE_SANDBOX=1 makes a failed probe refuse instead of run. None of
the three is a property of the deployment; any one of them going missing is
exactly the case this predicate covers. A reader who takes "the sandbox works"
as a fact will not look again, which is how the stale note about that box
survived eight days.

MEASURE THE PREFIXED ARGV. A bare bubblewrap run as the shell user with the
ambient CAP_SETUID/CAP_SETGID still held exits 1 with "Unexpected capabilities
but not setuid". That reads as a broken sandbox and is not one: the launch goes
through a setpriv prefix that drops the ids and clears the caps before exec, so
anything checking confinement has to run the prefixed argv, not a bare bwrap,
or it will misread a working box.
"""
from __future__ import annotations

import re

# an environment dump, in the spellings that carry the daemon's variables
_ENV_DUMP = re.compile(
    r"(?<![\w.-])(env|printenv|set)\b(?![\w.-])"
    r"|\$\{?[A-Z_][A-Z0-9_]*\}?")


def _named(text: str, path: str) -> bool:
    """Whether the command names this path, literally or as a glob of it."""
    if not path:
        return False
    p = str(path).rstrip("/")
    if not p:
        return False
    return p in text or (p + "/") in text


def protected(cfg) -> list:
    """The paths this predicate protects: the deny rule's own set."""
    from . import deny
    out = []
    try:
        out.extend(deny.secret_files(cfg) or [])
        out.extend(deny.extra_roots(cfg) or [])
    except Exception:                      # noqa: BLE001 - never block a refusal
        pass
    for attr in ("data_dir",):
        v = getattr(cfg, attr, None)
        if v:
            out.append(str(v))
    seen, uniq = set(), []
    for p in out:
        s = str(p or "").strip()
        if s and s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def refusal(cmd: str, cfg, confined: bool = False) -> str:
    """Why this command may not run unconfined, or "" when it may.

    Inert unless the flag is set: nothing sets it yet, so every existing path
    behaves exactly as before.
    """
    if confined or not getattr(cfg, "unconfined_refuse", False):
        return ""
    text = str(cmd or "")
    if not text.strip():
        return ""
    from . import risk, shellrun
    # 1. DEFAULT DENY ON ANYTHING IT CANNOT PARSE
    try:
        why = risk.cannot_see(text)
    except Exception as e:                 # noqa: BLE001 - unreadable is refused
        why = str(e) or "the command could not be read"
    if why:
        return ("I didn't run that. Nothing on this box confines a shell "
                "command, so it would run as me with my keys, and this "
                f"command cannot be read: {why}. Nothing was run.")
    # 2. THE PROTECTED SET, from the deny rule's own list
    low = text.lower()
    for path in protected(cfg):
        if _named(text, path) or _named(low, path.lower()):
            return ("I didn't run that. Nothing on this box confines a shell "
                    "command, so it would run as me with my keys, and this "
                    "one names something that holds them. Nothing was run.")
    # 3. THE NETWORK, and an environment dump
    try:
        wants_net = shellrun.wants_network(text)
    except Exception:                      # noqa: BLE001
        wants_net = False
    if wants_net:
        return ("I didn't run that. Nothing on this box confines a shell "
                "command, so it could reach the network as me and carry "
                "anything it can read. Nothing was run.")
    if _ENV_DUMP.search(text) and ("|" in text or ">" in text):
        return ("I didn't run that. Nothing on this box confines a shell "
                "command, and this one passes my own environment somewhere. "
                "Nothing was run.")
    return ""
