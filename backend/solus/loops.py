"""Every background loop, what it does, and how its liveness is known.

The poller got a supervisor because a dead one looked idle. The other loops
had the same hole: most of them catch their own errors, so a loop that
stopped working - or stopped doing anything at all - is invisible. This is
the one place that lists them, the heartbeat each one writes, and how long
it may go quiet before that counts as stuck. The list is checked against
the code by the test, so a new loop that nobody registered fails the build
rather than going silent in production (main 12-16).
"""
from __future__ import annotations

import ast
import time
from pathlib import Path

#: name -> label (his words), what it does, and how long it may be quiet
LOOPS = {
    "alive": {
        "label": "the liveness loop",
        "does": "writes the pulse that tells the next boot a kill from a "
                "clean stop",
        "stale_s": 120, "wrapped": True},
    "delivery": {
        "label": "the delivery loop",
        "does": "sends finished work to the channel he is on",
        "stale_s": 120, "wrapped": True},
    "schedule": {
        "label": "the schedule runner",
        "does": "fires the schedules he set",
        "stale_s": 180, "wrapped": True},
    "watch": {
        "label": "the watch loop",
        "does": "fires a watch whose condition has come true",
        "stale_s": 300, "wrapped": True},
    "jobs": {
        "label": "the nightly jobs",
        "does": "the prune, the weekly backup and the restore drill",
        "stale_s": 900, "wrapped": True},
    "turn_reaper": {
        "label": "the turn reaper",
        "does": "clears turns that were parked and never picked up",
        "stale_s": 300, "wrapped": True},
    "silence": {
        "label": "the silence sweep",
        "does": "speaks for an ask that ended with nothing said",
        "stale_s": 180, "wrapped": True},
    # the card sweep (solus/people, 12-16): expires a card whose window has
    # closed and closes what it opened. Unregistered, it would have been a
    # feature that silently never runs - the phantom-hang class.
    "approval": {
        "label": "the card sweep",
        "does": "expires a card whose window has closed and closes it",
        "stale_s": 300, "wrapped": True},
    "loop_heartbeat": {
        "label": "the loop pulse",
        "does": "proves the event loop is still scheduling",
        "stale_s": 30, "wrapped": True},
    "heartbeat": {
        "label": "the heartbeat",
        "does": "the check-in and review he turned on",
        "stale_s": 3600, "wrapped": True, "optional": True},
    "poll": {
        "label": "the poller",
        "does": "reads Telegram for new messages",
        "stale_s": 180, "wrapped": False},   # it has its own supervisor
    # selfmon and budget used to be registered HERE as well, under the same
    # two names, with different labels and shorter stale limits. The second
    # pair below silently replaced them - Python keeps the last key - so
    # those two entries never ran and their labels never appeared. Two loops
    # sharing a name means a report about "selfmon" could be about the one
    # that never runs, and a reader has no way to tell which (main 12-16).
    "reminder": {
        "label": "the reminder loop",
        "does": "kept for tests; the live one is the schedule runner",
        "stale_s": 0, "wrapped": False, "started": False},
    # the two loops the budget/health lineage brought in (12-16): registered
    # here rather than left unregistered, because a loop nobody registered
    # fails the build and dropping them would lose the health watch and the
    # store budget outright
    "selfmon": {
        "label": "the health watch",
        "does": "watches the box itself and speaks only when the answer "
                "changes",
        "stale_s": 1800, "wrapped": True, "optional": True},
    "budget": {
        "label": "the store budget",
        "does": "holds every store that grows to its bound",
        "stale_s": 3600, "wrapped": True, "optional": True},
}

#: loop-shaped functions that are not background loops
NOT_A_BACKGROUND_LOOP = {"_typing_loop", "_front_loop",
                         "_in_event_loop", "_delivery_loop_inner"}


def beat(agent, name: str) -> None:
    """One heartbeat: this loop is still turning.

    The wait it just left is cleared with the beat: a stale "waiting on"
    from three turns ago would be worse than none."""
    try:
        agent.__dict__.setdefault("_loop_beats", {})[name] = time.time()
        (agent.__dict__.setdefault("_loop_doing", {})).pop(name, None)
    except Exception:  # noqa: BLE001 - a beat never breaks the loop
        pass


def waiting(agent, name: str, doing: str) -> None:
    """This loop is about to block on something; say what.

    A stall line that only says what a loop is FOR ("it fires the schedules
    he set") leaves the question it was meant to answer - what was it doing
    when it stopped - unanswered. This is the live half of that answer
    (main 12-16)."""
    try:
        agent.__dict__.setdefault("_loop_doing", {})[name] = str(doing)[:80]
    except Exception:  # noqa: BLE001
        pass


def beats(agent) -> dict:
    return dict(agent.__dict__.get("_loop_beats") or {})


def state(agent, now: float | None = None) -> list[dict]:
    """Every registered loop, and how long ago it last turned."""
    now = float(now if now is not None else time.time())
    boot = getattr(agent, "_boot_ts", None)
    boot = float(now if boot is None else boot)
    got = beats(agent)
    out = []
    for name, spec in LOOPS.items():
        if spec.get("started", True) is False:
            continue
        last = got.get(name)
        age = now - (float(last) if last else boot)
        limit = float(spec.get("stale_s") or 0)
        out.append({"name": name, "label": spec["label"],
                    "does": spec["does"], "age_s": int(age),
                    "stale_s": int(limit),
                    "doing": (agent.__dict__.get("_loop_doing") or {}
                              ).get(name, ""),
                    "state": ("stuck" if limit and age > limit else "alive")})
    return out


def stuck(agent, now: float | None = None) -> list[dict]:
    return [r for r in state(agent, now) if r["state"] == "stuck"]


def loop_functions(root: str | Path) -> set[str]:
    """The loop-shaped functions the code actually has."""
    names = set()
    for p in sorted(Path(root).glob("*.py")):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name.endswith("_loop") and node.name.startswith(
                        "_"):
                names.add(node.name)
    return names


def unregistered(root: str | Path) -> list[str]:
    """Loop functions in the code that nobody has listed."""
    out = []
    for n in loop_functions(root):
        if n in NOT_A_BACKGROUND_LOOP:
            continue
        key = n[1:-len("_loop")] if n.endswith("_loop") else n.lstrip("_")
        if key not in LOOPS:
            out.append(n)
    return sorted(out)
