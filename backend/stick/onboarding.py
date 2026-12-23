"""Telegram onboarding for the app. A pairing lives in memory for ten
minutes: start -> the owner makes a bot with BotFather and the app hands us
its token (write-only) -> apply stores it with the allowed user ids.

The bot token is never returned, logged or put in an event. It is kept in
data/telegram.json (mode 0600) and loaded into the environment at start."""
from __future__ import annotations

import json
import os
import re
import secrets as _rand
import time
from datetime import datetime, timezone

TTL = 600
_TOKEN = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")
BOTFATHER = "https://t.me/BotFather?start=newbot"


class OnboardingError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


def _rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Onboarding:
    def __init__(self, data_dir: str, now=time.time):
        self.path = os.path.join(data_dir, "telegram.json")
        self.now = now
        self._p: dict[str, dict] = {}

    def _live(self, pid: str) -> dict:
        p = self._p.get(pid)
        if p is None:
            raise OnboardingError(404, "unknown pairing")
        if p["state"] != "expired" and self.now() > p["expires"]:
            p["state"], p["token"] = "expired", ""
        return p

    def start(self) -> dict:
        for k in [k for k, v in self._p.items()
                  if self.now() > v["expires"] + TTL]:
            del self._p[k]                       # old ones do not pile up
        pid = "tg-" + _rand.token_urlsafe(9)
        exp = self.now() + TTL
        self._p[pid] = {"state": "waiting", "token": "", "expires": exp}
        return {"pairing_id": pid, "qr_payload": BOTFATHER,
                "deep_link": BOTFATHER, "expires_at": _rfc3339(exp)}

    def submit_token(self, pid: str, token) -> dict:
        p = self._live(pid)
        if p["state"] == "expired":
            raise OnboardingError(409, "pairing expired")
        if not isinstance(token, str) or not _TOKEN.match(token.strip()):
            raise OnboardingError(400, "that does not look like a bot token")
        p["token"], p["state"] = token.strip(), "confirmed"
        return {"state": "confirmed"}

    def status(self, pid: str) -> dict:
        p = self._live(pid)
        out = {"state": p["state"]}
        if p["state"] == "confirmed":
            out["detail"] = "bot token received"
        elif p["state"] == "expired":
            out["detail"] = "pairing expired, start again"
        return out                               # never the token

    def apply(self, pid: str, ids) -> dict:
        p = self._live(pid)
        if p["state"] != "confirmed" or not p["token"]:
            raise OnboardingError(409, "no bot token yet")
        if (not isinstance(ids, list) or not ids
                or not all(isinstance(i, (str, int)) and not isinstance(i, bool)
                           and str(i).strip().isdigit() for i in ids)):
            raise OnboardingError(400, "allowed_user_ids is a list of numeric ids")
        users = sorted({int(str(i).strip()) for i in ids})
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"enabled": True, "token": p["token"],
                       "allowed_users": users}, f)
        os.replace(tmp, self.path)
        os.environ["SOLUS_TG_TOKEN"] = p["token"]
        del self._p[pid]
        return {"ok": True, "allowed": len(users), "restart": True}

    def cancel(self, pid: str) -> dict:
        self._p.pop(pid, None)
        return {"ok": True}


def load_saved(data_dir: str) -> dict:
    """What apply stored, for config.load: {} when nothing is paired."""
    try:
        with open(os.path.join(data_dir, "telegram.json")) as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("token") else {}
    except (OSError, ValueError):
        return {}
