"""DM pairing for Telegram: an unknown person who messages the bot gets a
one-time code, and the owner approves it from the app. No user ids to
type. The idea follows Hermes (MIT, gateway/pairing.py); this is our own
code. Codes are 8 characters from an alphabet with no look-alikes, drawn
with `secrets`, valid for an hour. At most 3 are pending, one request per
person per 10 minutes, and 5 wrong approvals lock approving for an hour.
Stored in one 0600 JSON file; codes are never logged."""

from __future__ import annotations

import json
import os
import re
import secrets
import time

# One Telegram owner. Pairing is how the owner links their own account
# when no ids were configured. Once an owner exists (configured or paired)
# nobody else gets a code, so strangers can neither queue up codes nor be
# approved. Fail counting applies only to callers that are not the owner.
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
GLOBAL_RATE = 60
CODE_LEN = 8
TTL = 3600
RATE = 600
MAX_PENDING = 3
MAX_FAILS = 5
LOCKOUT = 3600
DECLINE_INTERVAL = 86400   # one "this bot is private" per stranger per day


def scrub_codes(text: str) -> str:
    """A pairing code never leaves the message it was typed in.

    This module's promise is that codes are never logged, and the front door
    traces the first 60 characters of every message - so a code typed in chat
    landed in the trace, in the model's context and in the chat row
    (no-commands E, 12-21). Only a whole token of exactly CODE_LEN characters
    from ALPHABET is replaced, so ordinary words and ids survive untouched.
    """
    if not text:
        return text
    return re.sub(
        r"(?<![A-Za-z0-9])[" + re.escape(ALPHABET) + r"]{" + str(CODE_LEN) + r"}"
        r"(?![A-Za-z0-9])", "[pairing code]", text)


class Pairing:
    def __init__(self, path: str):
        self.path = path
        self.d = {"approved": {}, "pending": {}, "last": {}, "fails": [],
                  "lock_until": 0}
        try:
            with open(path) as f:
                self.d.update(json.load(f))
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)

    def _expire(self, now: float) -> None:
        self.d["pending"] = {c: v for c, v in self.d["pending"].items()
                             if v["at"] + TTL > now}

    def approved(self) -> set[int]:
        return {int(u) for u in self.d["approved"]}

    def owner(self) -> int | None:
        """The earliest approved person: the one Telegram owner."""
        rows = sorted(self.d["approved"].items(),
                      key=lambda kv: kv[1].get("at", 0))
        return int(rows[0][0]) if rows else None

    def request(self, user_id: int, name: str = "",
                now: float | None = None,
                owner_exists: bool = False) -> str | None:
        """A code for this person, or None when an owner already exists,
        a code was issued in the last minute, they asked too recently or
        too many codes are waiting."""
        now = time.time() if now is None else now
        self._expire(now)
        if owner_exists or self.owner() is not None:
            return None
        if now - float(self.d.get("last_any", 0)) < GLOBAL_RATE:
            return None
        uid = str(user_id)
        if uid in self.d["approved"]:
            return None
        if now - float(self.d["last"].get(uid, 0)) < RATE:
            return None
        if len(self.d["pending"]) >= MAX_PENDING:
            return None
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
        self.d["pending"][code] = {"user": uid, "name": name[:40], "at": now}
        self.d["last"][uid] = now
        self.d["last_any"] = now
        self._save()
        return code

    def pending(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        self._expire(now)
        return [{"user": v["user"], "name": v["name"],
                 "age_min": int((now - v["at"]) // 60)}
                for v in self.d["pending"].values()]

    def approve(self, code: str, now: float | None = None,
                count_fail: bool = True) -> int | None:
        """Approve a pending code. The app (the owner) calls this with
        count_fail=False, so typos never lock the owner out."""
        now = time.time() if now is None else now
        if count_fail and now < float(self.d["lock_until"]):
            return None
        if self.owner() is not None:
            return None
        self._expire(now)
        code = (code or "").strip().upper()
        v = self.d["pending"].pop(code, None)
        if v is None and not count_fail:
            return None
        if v is None:
            self.d["fails"] = [t for t in self.d["fails"]
                               if now - t < LOCKOUT] + [now]
            if len(self.d["fails"]) >= MAX_FAILS:
                self.d["lock_until"] = now + LOCKOUT
                self.d["fails"] = []
            self._save()
            return None
        self.d["approved"][v["user"]] = {"name": v["name"], "at": now}
        self._save()
        return int(v["user"])

    def revoke(self, user_id: int) -> bool:
        gone = self.d["approved"].pop(str(user_id), None) is not None
        if gone:
            self._save()
        return gone

    def decline_notice(self, user_id: int, now: float | None = None) -> bool:
        """True at most once per stranger per DECLINE_INTERVAL, so the bot
        can decline out loud (Hermes's one-time decline) instead of leaving
        an unknown sender on silence once an owner exists."""
        now = time.time() if now is None else now
        uid = str(user_id)
        declined = self.d.setdefault("declined", {})
        if now - float(declined.get(uid, 0)) < DECLINE_INTERVAL:
            return False
        declined[uid] = now
        self._save()
        return True

    def locked(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) < float(
            self.d["lock_until"])
