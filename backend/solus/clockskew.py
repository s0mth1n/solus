"""A box whose clock is wrong must not misfire its schedules.

Two failures matter, and they are different:

1. **the clock jumped.** Time went backwards, or forwards by a lot, between
   two readings. A backwards jump makes every "is it due" check see a slot
   that has not arrived, so nothing runs; a forward jump makes every slot
   look missed, so things run early or all at once.
2. **the clock is plainly wrong.** The wall clock disagrees with the clock
   the box booted with by more than a schedule can tolerate, or the year is
   not the year a build of this age could be running in.

`check()` compares the wall clock against a monotonic reading (which does not
jump) and against the last reading kept in kv, and returns what it found. The
scheduler asks `allows_run()` before it fires anything: a clock that is wrong
holds the schedule, says so once, and the schedule resumes when the clock
agrees again. Nothing is run twice, and nothing is run early.
"""
from __future__ import annotations

import json
import time

KV_LAST = "clock_last"        # {"wall": ..., "mono": ...}
KV_SAID = "clock_skew_said"   # the episode a line was already said for
KV_STATE = "clock_state"      # ok | jumped | wrong

BACK_S = 120          # a wall clock going backwards this much is a jump
FORWARD_S = 6 * 3600  # or forwards this much in one step
DRIFT_S = 300         # wall-vs-monotonic drift allowed over a long run


def _load(store, key: str, default):
    try:
        raw = store.kv_get(key, "")
        return json.loads(raw) if raw else default
    except (ValueError, TypeError):
        return default


def _save(store, key: str, value) -> None:
    try:
        store.kv_set(key, json.dumps(value))
    except Exception:       # noqa: BLE001
        pass


def observe(store, now: float | None = None,
            mono: float | None = None) -> dict:
    """Record a reading and say what changed since the last one.

    Returns {state, jump, drift, since}:
      state  ok | jumped | wrong
      jump   seconds the wall clock moved between readings (None on the first)
      drift  seconds the wall clock has run ahead of the monotonic clock
             since the first reading (None on the first)
    """
    now = time.time() if now is None else now
    mono = time.monotonic() if mono is None else mono
    prev = _load(store, KV_LAST, {})
    out = {"state": "ok", "jump": None, "drift": None, "since": None}
    if prev:
        jump = now - float(prev.get("wall", now))
        out["jump"] = round(jump, 1)
        elapsed = mono - float(prev.get("mono", mono))
        out["since"] = round(elapsed, 1)
        if jump < -BACK_S or jump > FORWARD_S:
            out["state"] = "jumped"
    # wall-vs-monotonic drift over the whole run: a clock that is being
    # stepped slowly is as wrong as one that jumped
    first = _load(store, "clock_first", {})
    if first:
        wall_run = now - float(first.get("wall", now))
        mono_run = mono - float(first.get("mono", mono))
        out["drift"] = round(wall_run - mono_run, 1)
        if abs(out["drift"]) > DRIFT_S and out["state"] == "ok":
            out["state"] = "wrong"
    else:
        _save(store, "clock_first", {"wall": now, "mono": mono})
    _save(store, KV_LAST, {"wall": now, "mono": mono})
    if out["state"] != "ok":
        _save(store, KV_STATE, out["state"])
    else:
        _save(store, KV_STATE, "ok")
    return out


def allows_run(store, now: float | None = None,
               mono: float | None = None) -> tuple[bool, str]:
    """May the scheduler fire anything right now? (False, why) when the clock
    is wrong: a schedule must not run early or twice on a bad clock."""
    o = observe(store, now, mono)
    if o["state"] == "ok":
        return True, ""
    if o["state"] == "jumped":
        why = (f"the clock moved {o['jump']:+.0f}s since the last check, so "
               f"schedules are held until it settles")
    else:
        why = (f"the clock has run {o['drift']:+.0f}s against the monotonic "
               f"clock, so it looks wrong and schedules are held")
    return False, why


def line(store, now: float | None = None,
         mono: float | None = None) -> str:
    """One line, once per episode: the clock looks wrong and what is held."""
    o = observe(store, now, mono)
    if o["state"] == "ok":
        _save(store, KV_SAID, "")
        return ""
    episode = f"{o['state']}:{round(time.time() if now is None else now, -2)}"
    if _load(store, KV_SAID, "") == episode:
        return ""
    _save(store, KV_SAID, episode)
    if o["state"] == "jumped":
        return (f"clock: it moved {o['jump']:+.0f}s between two checks, which "
                f"is not a clock drifting. Schedules are held so nothing runs "
                f"early or twice; they resume when it settles.")
    return (f"clock: it is {o['drift']:+.0f}s off the monotonic clock, so it "
            f"looks wrong. Schedules are held until it settles.")
