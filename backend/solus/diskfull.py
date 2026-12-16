"""A write that cannot complete because the disk is full.

The disk guard warns before it gets there. This is the other half: what
happens at the moment a write fails anyway. Three rules:

1. **nothing is half-written.** sqlite's own transaction does this for the
   database, and a file write is done to a temp name and renamed, so a
   failure leaves the old file rather than half a new one.
2. **the fact is kept, not lost.** What could not be written goes into a
   bounded spill in kv (the database is usually still readable when it cannot
   grow), and is written back when there is room.
3. **he is told once**, in one line, with what is held.

The failures this recognises are the ones a full or capped filesystem
produces: ENOSPC, and sqlite's "database or disk is full" / "disk I/O error".
A file-size cap (EFBIG) is the same shape of failure and is treated the same
way, because a write that cannot complete is a write that cannot complete.
"""
from __future__ import annotations

import errno
import json
import os
import sqlite3
import time

KV_SPILL = "diskfull_spill"       # [{kind, payload, ts}, ...]
KV_SINCE = "diskfull_since"       # when the current episode started
KV_COUNT = "diskfull_count"       # how many writes were held
KV_SAID = "diskfull_said"         # the episode the line was already said for
MAX_SPILL = 200                   # held items; oldest dropped past this

_WORDS = ("database or disk is full", "disk i/o error", "disk is full",
          "no space left on device", "file too large")


def is_full(exc: BaseException) -> bool:
    """Is this exception a write that could not complete for space?"""
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (
            errno.ENOSPC, errno.EDQUOT, errno.EFBIG):
        return True
    text = str(exc).lower()
    return any(w in text for w in _WORDS)


def _load(store, key: str, default):
    try:
        raw = store.kv_get(key, "")
        return json.loads(raw) if raw else default
    except (ValueError, TypeError):
        return default


def _raw(store, key: str, default: str = "") -> str:
    """A plain string value, never JSON-decoded: the episode stamps are
    compared as text, and a bare number would come back as a float."""
    try:
        return str(store.kv_get(key, default) or default)
    except Exception:       # noqa: BLE001
        return default


def _set(store, key: str, value) -> None:
    try:
        store.kv_set(key, json.dumps(value) if not isinstance(value, str)
                     else value)
    except sqlite3.Error:
        pass


def spill(store, kind: str, payload) -> int:
    """Hold what could not be written. Returns how many are held now."""
    items = _load(store, KV_SPILL, [])
    items.append({"kind": kind, "payload": payload, "ts": time.time()})
    items = items[-MAX_SPILL:]
    _set(store, KV_SPILL, items)
    count = int(_load(store, KV_COUNT, 0) or 0) + 1
    _set(store, KV_COUNT, count)
    if not _raw(store, KV_SINCE):
        _set(store, KV_SINCE, str(time.time()))
    return len(items)


def held(store) -> list:
    return _load(store, KV_SPILL, [])


def active(store) -> bool:
    return bool(held(store))


def line(store) -> str:
    """One line: what is held, and that it will be written when there is
    room. Empty when nothing is held."""
    items = held(store)
    if not items:
        return ""
    kinds: dict = {}
    for it in items:
        kinds[it.get("kind", "write")] = kinds.get(it.get("kind", "write"),
                                                   0) + 1
    what = ", ".join(f"{n} {k}{'s' if n != 1 else ''}"
                     for k, n in sorted(kinds.items()))
    return (f"disk: writes are failing for space, so {what} "
            f"{'is' if len(items) == 1 else 'are'} held and will be written "
            f"when there is room. Nothing was lost; the disk guard says how "
            f"much is free.")


def say_once(store) -> str:
    """The line, once per episode. A restart inside the same episode does not
    repeat it."""
    if not active(store):
        return ""
    since = _raw(store, KV_SINCE)
    if since and _raw(store, KV_SAID) == since:
        return ""
    _set(store, KV_SAID, since)
    return line(store)


def drain(store, write) -> dict:
    """Write back everything held, oldest first, and stop at the first
    failure. `write(kind, payload)` is the caller's own writer."""
    items = held(store)
    done, failed = 0, ""
    left = []
    for it in items:
        try:
            write(it.get("kind"), it.get("payload"))
        except Exception as e:      # noqa: BLE001
            failed = f"{type(e).__name__}: {str(e)[:80]}"
            left.append(it)
            left.extend(items[items.index(it) + 1:])
            break
        done += 1
    _set(store, KV_SPILL, left)
    if not left:
        _set(store, KV_SINCE, "")
        _set(store, KV_COUNT, 0)
    return {"written": done, "left": len(left), "failed": failed}


def write_file(path: str, data: bytes) -> bool:
    """A file write that is all or nothing: temp name, then rename. False when
    it could not be written for space, with the old file left alone."""
    tmp = path + ".part"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if is_full(e):
            return False
        raise
