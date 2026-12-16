"""Short-lived links to one file, so a big file is a tap instead of a puzzle.

The channel has a cap (50MB on Telegram), and the way this box has been
getting a bigger file to him is to cut it into parts and tell him to join them
with `cat`. That is machinery leaking into his experience: the file he asked
for arrives as `bundle.zip.part1of2`, `part2of2`, and a shell command.

A link replaces it where a link can work. The app already serves files behind
its bearer token; a tap from a chat opens a browser, which cannot send that
header, so the link carries its own credential - the same shape as the
consent pages in solus/consent.py, and the same rules:

  * only the sha256 of the token is stored, so a copy of the store cannot be
    turned back into working links;
  * it expires, and an expired link and an unknown one answer the same way;
  * it names ONE file, fixed when it was minted, so the link cannot be edited
    into a different path;
  * the file is read from the path that was minted and must still exist.

Where no link can be made - no public base url configured, the app turned
off, or the file already gone - the caller falls back to the split, which is
still the honest answer for a channel that genuinely cannot take the file.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets as _rand
import time

TTL = 3600                 # an hour: long enough to tap, short enough to be
MAX_LINKS = 50             # a bounded list, oldest dropped first
KEY = "dl_links"
PREFIX = "/d/"


def _hash(token: str) -> str:
    return hashlib.sha256(str(token).encode()).hexdigest()


def _load(store) -> list:
    try:
        rows = json.loads(store.kv_get(KEY, "[]") or "[]")
    except (ValueError, TypeError):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _save(store, rows: list) -> None:
    store.kv_set(KEY, json.dumps(rows[-MAX_LINKS:]))


def mint(store, path: str, name: str = "", ttl: int = TTL,
         now: float | None = None) -> str:
    """A token for this one file, live for `ttl` seconds."""
    now = time.time() if now is None else float(now)
    life = max(60, min(86400, int(ttl or TTL)))
    rows = [r for r in _load(store) if float(r.get("exp") or 0) > now]
    token = _rand.token_urlsafe(24)
    rows.append({"h": _hash(token),
                 "path": str(path),
                 "name": str(name or os.path.basename(str(path))),
                 "made": now, "exp": now + life})
    _save(store, rows)
    return token


def resolve(store, token: str, now: float | None = None):
    """{"path", "name"} for a live token, or None.

    Expired, unknown and gone-file all return None: the caller answers one
    way, so a probe cannot tell a link that existed from one that never did.
    """
    now = time.time() if now is None else float(now)
    if not token:
        return None
    want = _hash(str(token))
    for r in _load(store):
        if r.get("h") != want:
            continue
        if float(r.get("exp") or 0) <= now:
            return None
        path = str(r.get("path") or "")
        if not path or not os.path.isfile(path):
            return None
        return {"path": path,
                "name": str(r.get("name") or os.path.basename(path))}
    return None


def url(store, path: str, name: str, base: str, ttl: int = TTL) -> str:
    """The full link, or "" when there is no base to put in front of it.

    An empty base is not an error to swallow quietly: the caller uses "" to
    mean "no link is possible here, fall back", and says so in its own words.
    """
    base = str(base or "").rstrip("/")
    if not base:
        return ""
    return base + PREFIX + mint(store, path, name, ttl=ttl)


def prune(store, now: float | None = None) -> int:
    """Drop expired rows. Called on mint, exposed for a sweep."""
    now = time.time() if now is None else float(now)
    rows = _load(store)
    live = [r for r in rows if float(r.get("exp") or 0) > now]
    if len(live) != len(rows):
        _save(store, live)
    return len(rows) - len(live)
