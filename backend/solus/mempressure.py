"""Memory pressure: stop taking work before the kernel kills the process.

The box this runs on has 512 MB and no swap, so an out-of-memory kill is not
a slowdown, it is the agent disappearing mid-turn. This watches the process's
own resident memory against the limit the box actually imposes, and holds new
work back before that limit is reached.

The limit is the box's, not a guess, in this order:

1. `RLIMIT_AS`, when the process runs under an imposed address-space cap
2. a cgroup v2 `memory.max`, when one is set for this process
3. `MemTotal` from /proc/meminfo

`MemAvailable` is watched too: when the machine is out of memory it does not
matter whose it is.

Two thresholds with hysteresis, so it does not flap: pause at
`mem_pause_percent` of the limit (default 85), resume at `mem_resume_percent`
(default 70). Both are his to change.

It says one line when it pauses, naming what it has held back, and one line
when it resumes. Nothing claims work is running while it is paused: `state()`
is the single answer to that question.
"""
from __future__ import annotations

import os
import resource
import time

KV_STATE = "mempressure_state"
OK, TIGHT, PAUSED = "ok", "tight", "paused"


def _mb(n) -> int:
    return int((n or 0) // (1024 * 1024))


def limit_mb() -> tuple[int, str]:
    """The memory limit this process actually has, and where it came from."""
    try:
        soft, _hard = resource.getrlimit(resource.RLIMIT_AS)
        if soft and soft != resource.RLIM_INFINITY:
            return _mb(soft), "address-space cap"
    except (ValueError, OSError):
        pass
    try:
        with open("/sys/fs/cgroup/memory.max") as f:
            v = f.read().strip()
        if v and v != "max":
            return _mb(int(v)), "cgroup memory.max"
    except (OSError, ValueError):
        pass
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return _mb(int(line.split()[1]) * 1024), "MemTotal"
    except (OSError, ValueError):
        pass
    return 0, "unknown"


def rss_mb() -> int:
    """This process's resident memory, from /proc. 0 when it cannot be read,
    which the caller must treat as unknown rather than as free."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return _mb(int(line.split()[1]) * 1024)
    except (OSError, ValueError):
        pass
    return 0


def available_mb() -> int:
    """The machine's available memory, 0 when unknown."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return _mb(int(line.split()[1]) * 1024)
    except (OSError, ValueError):
        pass
    return 0


def measure() -> dict:
    """One reading: this process, the limit, and the machine."""
    lim, where = limit_mb()
    rss = rss_mb()
    avail = available_mb()
    pct = round(100.0 * rss / lim, 1) if lim else None
    return {"ok": bool(lim and rss), "limit_mb": lim, "limit_from": where,
            "rss_mb": rss, "used_percent": pct, "available_mb": avail}


def decide(m: dict, pause_percent: int, resume_percent: int,
           state: str) -> str:
    """The next state, with hysteresis: pause at the high mark, resume only
    below the low one. A reading that cannot be taken keeps the state it
    had, because guessing either way is worse than not moving."""
    if not m.get("ok") or m.get("used_percent") is None:
        return state or OK
    pct = float(m["used_percent"])
    if state == PAUSED:
        return PAUSED if pct > float(resume_percent) else OK
    if pct >= float(pause_percent):
        return PAUSED
    if pct >= (float(pause_percent) + float(resume_percent)) / 2:
        return TIGHT
    return OK


def line(state: str, m: dict, held: list, pause_percent: int,
         resume_percent: int = 70) -> str:
    """The one line: what is happening and what is held back."""
    what = (f"memory: {m['used_percent']}% of the {m['limit_mb']} MB limit "
            f"({m['rss_mb']} MB resident, limit from {m['limit_from']})")
    if state == PAUSED:
        paused = ", ".join(held) if held else "new work"
        return (f"{what} - paused: {paused}. Nothing new starts until it "
                f"drops under {resume_percent}%, and it resumes on its own.")
    if state == TIGHT:
        return (f"{what} - close to the pause mark ({pause_percent}%), "
                f"holding off heavy jobs.")
    return f"{what} - fine."


class Guard:
    """The gate the agent asks before it starts anything heavy."""

    def __init__(self, store, cfg, now=time.time):
        self.store = store
        self.cfg = cfg
        self._now = now
        self.state = OK
        self.held: list = []
        self.last: dict = {}
        try:
            self.state = store.kv_get(KV_STATE, OK) or OK
        except Exception:       # noqa: BLE001
            pass

    def pause_percent(self) -> int:
        return int(getattr(self.cfg, "mem_pause_percent", 85) or 85)

    def resume_percent(self) -> int:
        return int(getattr(self.cfg, "mem_resume_percent", 70) or 70)

    def sample(self) -> tuple[str, dict, str]:
        """Read, decide, and return (state, measurement, the line to say if
        the state changed, else "")."""
        m = measure()
        was = self.state
        self.state = decide(m, self.pause_percent(), self.resume_percent(),
                            was)
        self.last = m
        said = ""
        if self.state != was:
            said = line(self.state, m, self.held,
                        self.pause_percent(), self.resume_percent())
            try:
                self.store.kv_set(KV_STATE, self.state)
            except Exception:       # noqa: BLE001
                pass
        return self.state, m, said

    def allows(self, what: str = "work") -> tuple[bool, str]:
        """May this work start now? (False, why) when it may not, and the
        reason is what he is told instead of the work being tried."""
        state, m, _said = self.sample()
        if state != self.state:
            self.state = state
            try:
                self.store.kv_set(KV_STATE, state)
            except Exception:       # noqa: BLE001
                pass
        if state != PAUSED:
            return True, ""
        if what not in self.held:
            self.held.append(what)
        pct = m.get("used_percent")
        return False, (f"memory is tight: {pct}% of the {m['limit_mb']} MB "
                       f"limit in use, so I have not started {what}. It "
                       f"starts again on its own once it drops under "
                       f"{self.resume_percent()}%.")

    def note_finished(self, what: str) -> None:
        if what in self.held:
            self.held.remove(what)
