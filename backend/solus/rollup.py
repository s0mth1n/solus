"""Daily activity rollup (survey 16): counts per day kept in kv, so
"how did the last week go" survives the 1 MB log rotation. Turns, tasks
done/failed, tool errors by tool, provider errors by provider. Tokens come
from the usage table at read time (already per day), never double-counted.
No log levels, no exporters, nothing leaves the phone."""
from __future__ import annotations

import json
import os
import time

from . import usage

_PREFIX = "rollup:"
_FLUSH_S = 60.0
KEEP_DAYS = 30
_mem: dict = {}          # day -> counts, not yet written
_last_flush = [0.0]


def _sid(store):
    """A stable identity for a Store: its data dir, which is what a rollup
    belongs to. id(store) is reused by the interpreter once a Store is
    garbage collected, so two different stores could share pending counts."""
    d = getattr(store, "data_dir", None)
    return os.path.abspath(d) if d else id(store)


def _empty() -> dict:
    return {"turns": 0, "tasks_done": 0, "tasks_failed": 0,
            "tool_errors": {}, "provider_errors": {}}


def _load(store, day: str) -> dict:
    try:
        d = json.loads(store.kv_get(_PREFIX + day) or "{}")
    except (ValueError, TypeError):
        d = {}
    base = _empty()
    base.update({k: v for k, v in d.items() if k in base})
    return base


def note(store, event: str, fields: dict, day: str | None = None) -> None:
    """Count one trace event if it is one we roll up. Never raises."""
    try:
        if event == "turn_start":
            kind = "turns"
        elif event == "task_finish":
            kind = "tasks_failed" if fields.get("status") == "failed" \
                else "tasks_done" if fields.get("status") == "done" else ""
        elif event == "tool_call" and fields.get("ok") is False:
            kind = "tool_errors"
        elif event == "provider_error":
            kind = "provider_errors"
        else:
            return
        if not kind:
            return
        day = day or usage.today()
        # KEYED BY THE STORE'S OWN DATA DIR, NOT id(store) (12-11). id() is
        # a PROXY for identity and Python reuses addresses: a test's Store
        # is freed, the next test's Store lands on the same address, and it
        # inherits the previous test's unflushed counts for that day. That
        # is how test_logging16's week summary started failing under xdist -
        # another test's turn_start counts were flushed into ITS store.
        key = (_sid(store), day)
        c = _mem.get(key)
        if c is None:
            c = _mem[key] = _load(store, day)
        if kind == "tool_errors":
            n = str(fields.get("tool") or "?")[:40]
            c[kind][n] = c[kind].get(n, 0) + 1
        elif kind == "provider_errors":
            n = str(fields.get("provider") or "?")[:40]
            c[kind][n] = c[kind].get(n, 0) + 1
        else:
            c[kind] += 1
        if time.time() - _last_flush[0] >= _FLUSH_S:
            flush(store)
    except Exception:
        pass


def flush(store) -> None:
    """Write pending counts to kv (throttled on the hot path, forced at
    the nightly job and on clean shutdown)."""
    try:
        sid = _sid(store)
        for (s, day), c in list(_mem.items()):
            if s == sid:
                store.kv_set(_PREFIX + day, json.dumps(c))
        _last_flush[0] = time.time()
    except Exception:
        pass


def prune(store, keep_days: int = KEEP_DAYS) -> None:
    """Drop rollups older than keep_days (kv keys sort by date)."""
    try:
        cut = usage.today(keep_days)
        for r in store.db.execute(
                "SELECT k FROM kv WHERE k LIKE ?", (_PREFIX + "%",)).fetchall():
            if r[0][len(_PREFIX):] < cut:
                store.kv_del(r[0])
    except Exception:
        pass


def _tokens(store, day: str) -> tuple[int, int]:
    try:
        r = store.db.execute(
            "SELECT COALESCE(SUM(prompt),0), COALESCE(SUM(completion),0) "
            "FROM usage WHERE day=?", (day,)).fetchone()
        return int(r[0]), int(r[1])
    except Exception:
        return 0, 0


def days(store, n: int = 7) -> list[dict]:
    """The last n days, newest first, each with tokens in/out."""
    flush(store)
    out = []
    for i in range(n):
        day = usage.today(i)
        c = _load(store, day)
        c["day"] = day
        c["tokens_in"], c["tokens_out"] = _tokens(store, day)
        out.append(c)
    return out


def summary(store, n: int = 7) -> str:
    """One plain line for the doctor."""
    rows = days(store, n)
    tot = _empty()
    tin = tout = 0
    for r in rows:
        tot["turns"] += r["turns"]
        tot["tasks_done"] += r["tasks_done"]
        tot["tasks_failed"] += r["tasks_failed"]
        for k in ("tool_errors", "provider_errors"):
            for name, v in r[k].items():
                tot[k][name] = tot[k].get(name, 0) + v
        tin += r["tokens_in"]
        tout += r["tokens_out"]

    def top(d):
        items = sorted(d.items(), key=lambda kv: -kv[1])[:3]
        return ", ".join(f"{k} {v}" for k, v in items) or "none"
    return (f"Last {n} days: {tot['turns']} turns, {tot['tasks_done']} "
            f"tasks done, {tot['tasks_failed']} failed; tool errors: "
            f"{top(tot['tool_errors'])}; provider errors: "
            f"{top(tot['provider_errors'])}; tokens {tin:,} in, "
            f"{tout:,} out.")
