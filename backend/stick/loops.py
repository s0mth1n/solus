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
        "stale_s": 120, "period_s": 20, "wrapped": True},
    "delivery": {
        "label": "the delivery loop",
        "does": "sends finished work to the channel he is on",
        # no period: it blocks on the queue, so its quiet is judged by the
        # work it has not delivered, not by a clock
        "stale_s": 120, "wrapped": True},
    "schedule": {
        "label": "the schedule runner",
        "does": "fires the schedules he set",
        "stale_s": 180, "period_s": 30, "wrapped": True},
    "watch": {
        "label": "the watch loop",
        "does": "fires a watch whose condition has come true",
        "stale_s": 300, "period_s": 20, "wrapped": True},
    "jobs": {
        "label": "the nightly jobs",
        "does": "the prune, the weekly backup and the restore drill",
        "stale_s": 900, "period_cfg": "jobs_poll_s", "wrapped": True},
    "turn_reaper": {
        "label": "the turn reaper",
        "does": "clears turns that were parked and never picked up",
        "stale_s": 300, "period_s": 15, "wrapped": True},
    "silence": {
        "label": "the silence sweep",
        "does": "speaks for an ask that ended with nothing said",
        "stale_s": 180, "period_s": 20, "wrapped": True},
    # the WAL checkpoint (stick/store.py, 12-17): a WAL stuck at its
    # autocheckpoint threshold is what a checkpoint that keeps failing looks
    # like, and the SIGBUS that killed the deployed box at 22:04:27 had one
    # sitting behind it. Registered so a checkpoint loop that dies is a
    # stall somebody hears about, not a silent growth.
    "wal": {
        "label": "the WAL checkpoint",
        "does": "truncates the write-ahead log and records what the "
                "checkpoint did",
        "stale_s": 600, "period_s": 300, "wrapped": True},
    # a download that finishes while he is not in a turn (stick/downloads.py,
    # 12-16): the file lands in his folder without a turn having to run
    "downloads": {
        "label": "the downloads sweep",
        "does": "copies a finished download into his folder",
        "stale_s": 180, "period_s": 30, "wrapped": True},
    # the card sweep (stick/people, 12-16): expires a card whose window has
    # closed and closes what it opened. Unregistered, it would have been a
    # feature that silently never runs - the phantom-hang class.
    "approval": {
        "label": "the card sweep",
        "does": "expires a card whose window has closed and closes it",
        "stale_s": 300, "period_s": 20, "wrapped": True},
    # the process watch (stick/procs.py, row 71): a background command that
    # ends or dies is a line he reads, not a row nobody looks at. Unregistered,
    # it would be a feature that silently never runs - the phantom-hang class.
    "processes": {
        "label": "the process watch",
        "does": "says when a background process ends or dies",
        "stale_s": 120, "period_s": 10, "wrapped": True},
    # row 142: a quiet chat on a cached route is folded at the cache edge
    "idle_fold": {
        "label": "the idle summary check",
        "does": "folds a chat that has gone quiet before the model's cache "
                "runs out",
        "stale_s": 120, "period_s": 30, "wrapped": True},
    "loop_heartbeat": {
        "label": "the loop pulse",
        "does": "proves the event loop is still scheduling",
        "stale_s": 30, "period_s": 1, "wrapped": True},
    "heartbeat": {
        "label": "the heartbeat",
        "does": "runs the check-in and review he turned on",
        "stale_s": 3600, "period_cfg": "heartbeat_minutes",
        "wrapped": True, "optional": True},
    "poll": {
        "label": "the poller",
        "does": "reads Telegram for new messages",
        # A LOOP THE CONFIG TURNED OFF IS NOT A STUCK LOOP (issue #295): with
        # Telegram off nothing starts a poller, and this registry entry still
        # listed it - so the stall watcher called it stuck about three minutes
        # into every boot and told the owner the poller had stopped, on a box
        # that never had one. gate_cfg names the config switch that decides
        # whether the loop exists at all.
        "gate_cfg": "telegram_enabled",
        "stale_s": 180, "period_s": 30, "wrapped": False},  # own supervisor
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
        "stale_s": 1800, "period_cfg": "selfmon_minutes",
        "wrapped": True, "optional": True},
    "poller_watch": {
        "label": "the poller's watchdog",
        "does": "asks, every minute, whether the poller is still completing "
                "round trips, and tells him once if it is not",
        # a minute apart and deaf at 150s: 300s of quiet is a stuck check
        "stale_s": 300, "period_s": 60, "wrapped": True, "optional": True},
    "budget": {
        "label": "the store budget",
        "does": "holds every store that grows to its bound",
        "stale_s": 3600, "period_cfg": "budget_minutes",
        "wrapped": True, "optional": True},
}

#: loop-shaped functions that are not background loops
NOT_A_BACKGROUND_LOOP = {"_typing_loop", "_front_loop",
                         "_in_event_loop", "_delivery_loop_inner",
                         # the hook coalescer's own window timer: started by
                         # hooks.start, drained and stopped by hooks.stop
                         "_coalesce_window_loop"}


def beat(agent, name: str) -> None:
    """One heartbeat: this loop is still turning.

    The wait it just left is cleared with the beat: a stale "waiting on"
    from three turns ago would be worse than none."""
    try:
        agent.__dict__.setdefault("_loop_beats", {})[name] = time.time()
        (agent.__dict__.setdefault("_loop_doing", {})).pop(name, None)
        # the sleep it declared is over: a loop that wakes and then wedges
        # must not keep the allowance it was given for the sleep it finished
        (agent.__dict__.setdefault("_loop_idle_s", {})).pop(name, None)
    except Exception:  # noqa: BLE001 - a beat never breaks the loop
        pass


def waiting(agent, name: str, doing: str, seconds: float | None = None) -> None:
    """This loop is about to block on something; say what, and for how long.

    A stall line that only says what a loop is FOR ("it fires the schedules
    he set") leaves the question it was meant to answer - what was it doing
    when it stopped - unanswered. This is the live half of that answer
    (main 12-16).

    seconds is the loop's own declaration of how long it expects to be
    quiet, and it is what lets a watchdog tell a sleeping loop from a dead
    one without a fixed window guessing on its behalf. Hermes does the same
    thing for its startup watchdog (hermes_startup_watchdog.py:
    kick_startup_watchdog extends the deadline before "intentionally
    blocking with ~zero CPU activity", report_startup_progress leases the
    time a phase honestly expects). A declaration is cleared by the next
    beat, so a loop that woke up and then wedged cannot hide behind the
    sleep it already finished (main 12-16)."""
    try:
        agent.__dict__.setdefault("_loop_doing", {})[name] = str(doing)[:80]
        if seconds is not None:
            agent.__dict__.setdefault("_loop_idle_s", {})[name] = max(
                0.0, float(seconds))
    except Exception:  # noqa: BLE001
        pass


def beats(agent) -> dict:
    return dict(agent.__dict__.get("_loop_beats") or {})


def period_s(agent, spec) -> float:
    """How long this loop waits between turns, in seconds.

    A loop's cadence is either fixed in the registry (a pulse that sleeps a
    set number of seconds) or taken from the config, which is where the
    heartbeat, the health watch, the store budget and the job poller get
    their interval. The field is named in the entry as period_cfg, and the
    config's own naming says how to read it: a field ending in _minutes is
    minutes, anything else is seconds."""
    field = spec.get("period_cfg")
    if field:
        try:
            v = float(getattr(agent.cfg, field, 0) or 0)
        except (AttributeError, TypeError, ValueError):
            return 0.0
        return v * 60.0 if str(field).endswith("_minutes") else v
    try:
        return float(spec.get("period_s") or 0)
    except (TypeError, ValueError):
        return 0.0


def idle_wait(agent, name: str) -> float:
    """The quiet this loop declared for itself when it last went to sleep."""
    try:
        return float((agent.__dict__.get("_loop_idle_s") or {}).get(name, 0)
                     or 0)
    except (TypeError, ValueError):
        return 0.0


def runs(agent, spec) -> bool:
    """False when the loop is switched off, so the watchdog leaves it be.

    The heartbeat, the health watch and the store budget are turned off by
    setting their interval to 0, and boot does not start them. The registry
    still listed them, so an off loop was reported stuck for not turning:
    an hourly page about a feature he had switched off, in a sentence that
    did not parse (main 12-16)."""
    if spec.get("started", True) is False:
        return False
    gate = spec.get("gate_cfg")
    if gate and not getattr(getattr(agent, "cfg", None), gate, False):
        # the feature this loop serves is switched off, so there is no loop to
        # be late: the poller exists only when Telegram does (issue #295)
        return False
    if spec.get("period_cfg") and period_s(agent, spec) <= 0:
        return False
    return True


def stale_limit(agent, spec, name: str = "") -> float:
    """How long this loop may be quiet before its silence counts as a stall.

    The stale_s window is the allowance for one pass: how long a turn of
    work may take before the loop is treated as hung. A loop that sleeps
    between passes is allowed that sleep on top, because a sleep is not a
    pass. The store budget sleeps six hours on the default config against a
    one-hour allowance, so it read as stuck for five hours of every six and
    paged him once a window for sleeping as told (main 12-16); the
    heartbeat does the same above a sixty-minute interval. A loop that
    sleeps for none of it - a pulse, or the delivery loop waiting on a
    queue - keeps the allowance alone."""
    try:
        base = float(spec.get("stale_s") or 0)
    except (TypeError, ValueError):
        base = 0.0
    # the loop's own declaration wins when it is longer than the registry's
    # idea of its cadence: the loop knows what it just went to sleep for,
    # and a declaration cannot drift out of date the way a second copy of
    # the number in a table can
    return base + max(max(0.0, period_s(agent, spec)),
                      idle_wait(agent, name))


def state(agent, now: float | None = None) -> list[dict]:
    """Every registered loop, and how long ago it last turned."""
    now = float(now if now is not None else time.time())
    boot = getattr(agent, "_boot_ts", None)
    boot = float(now if boot is None else boot)
    got = beats(agent)
    out = []
    for name, spec in LOOPS.items():
        if not runs(agent, spec):
            continue
        last = got.get(name)
        age = now - (float(last) if last else boot)
        limit = stale_limit(agent, spec, name)
        out.append({"name": name, "label": spec["label"],
                    "does": spec["does"], "age_s": int(age),
                    "stale_s": int(limit),
                    "wait_s": int(idle_wait(agent, name)),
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
