"""Messaging platform settings for the app's Messaging page.

Six platforms, each with named fields. Secret fields (tokens, passwords) are
write-only: the API says set or unset and never returns the value, and the
value never goes into a log or an event. Everything lives in
data/messaging.json (mode 0600).

Only Telegram has a running gateway in this build; the others are saved and
shown as such, so the page never claims a connection that is not there."""
from __future__ import annotations

import json
import os
import re

# id -> (name, runtime, [(key, label, required, secret)])
PLATFORMS: dict[str, tuple] = {
    "telegram": ("Telegram", True, [
        ("bot_token", "Bot token", True, True),
        ("allowed_user_ids", "Allowed user IDs", True, False)]),
    "whatsapp": ("WhatsApp", False, [
        ("phone_number_id", "Phone number ID", True, False),
        ("access_token", "Access token", True, True),
        # the app secret is what verifies Meta's webhook signature: without
        # it the channel refuses every POST, so it is required
        ("app_secret", "App secret", True, True),
        ("verify_token", "Verify token", False, True),
        ("allowed_numbers", "Allowed numbers", True, False)]),
    "discord": ("Discord", False, [
        ("bot_token", "Bot token", True, True),
        ("allowed_user_ids", "Allowed user IDs", True, False),
        ("home_channel_id", "Home channel ID", False, False)]),
    "slack": ("Slack", False, [
        ("bot_token", "Bot token", True, True),
        ("app_token", "App token", True, True),
        ("allowed_user_ids", "Allowed user IDs", True, False)]),
    "signal": ("Signal", False, [
        ("account", "Account number", True, False),
        ("http_url", "signal-cli URL", True, False),
        ("allowed_numbers", "Allowed numbers", True, False)]),
    "matrix": ("Matrix", False, [
        ("homeserver", "Homeserver URL", True, False),
        ("access_token", "Access token", True, True),
        ("room_id", "Room ID", True, False),
        ("allowed_user_ids", "Allowed user IDs", False, False)]),
    "teams": ("Microsoft Teams", False, [
        ("webhook_url", "Webhook URL", True, True),
        ("allowed_user_ids", "Allowed user IDs", False, False)]),
    "email": ("Email", False, [
        ("address", "Address", True, False),
        ("password", "App password", True, True),
        ("imap_host", "IMAP host", True, False),
        ("smtp_host", "SMTP host", True, False),
        ("allowed_senders", "Allowed senders", True, False)]),
}
_VAL_MAX = 2000
_NUMERIC_LISTS = {"allowed_user_ids"}
_LIST_OK = re.compile(r"^[\w@+.,:\- ]*$")


class MessagingError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


class Messaging:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, "messaging.json")

    def _load(self) -> dict:
        try:
            with open(self.path) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict) -> None:
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, self.path)

    def _view(self, pid: str, cur: dict, telegram_live: bool) -> dict:
        name, runtime, fields = PLATFORMS[pid]
        vals = cur.get("fields") or {}
        out_fields = []
        for key, label, req, secret in fields:
            v = vals.get(key) or ""
            f = {"key": key, "label": label, "required": req,
                 "secret": secret, "set": bool(v)}
            if v and not secret:
                f["value"] = v           # ids and hosts are not secrets
            out_fields.append(f)
        missing = [f["key"] for f in out_fields if f["required"] and not f["set"]]
        enabled = bool(cur.get("enabled"))
        if not runtime:
            status = "saved" if enabled and not missing else (
                "needs setup" if missing else "off")
        elif missing:
            status = "needs setup"
        elif enabled:
            status = "connected" if (pid != "telegram" or telegram_live) \
                else "restart to connect"
        else:
            status = "off"
        return {"id": pid, "name": name, "enabled": enabled,
                "configured": not missing, "status": status,
                "runs_here": runtime, "missing": missing,
                "fields": out_fields}

    def listing(self, telegram_live: bool = False) -> list[dict]:
        d = self._load()
        return [self._view(p, d.get(p) or {}, telegram_live) for p in PLATFORMS]

    def update(self, pid: str, enabled, fields, clear,
               telegram_live: bool = False) -> dict:
        if pid not in PLATFORMS:
            raise MessagingError(404, "unknown platform")
        spec = {k: (secret) for k, _l, _r, secret in PLATFORMS[pid][2]}
        if enabled is not None and not isinstance(enabled, bool):
            raise MessagingError(400, "enabled is true or false")
        fields = fields if fields is not None else {}
        clear = clear if clear is not None else []
        if not isinstance(fields, dict) or not isinstance(clear, list):
            raise MessagingError(400, "fields is an object, clear a list")
        d = self._load()
        cur = d.setdefault(pid, {"enabled": False, "fields": {}})
        vals = cur.setdefault("fields", {})
        for k, v in fields.items():
            if k not in spec:
                raise MessagingError(400, f"unknown field {k}")
            if not isinstance(v, (str, list)):
                raise MessagingError(400, f"{k} must be text")
            if isinstance(v, list):
                v = ",".join(str(i).strip() for i in v)
            v = v.strip()
            if len(v) > _VAL_MAX:
                raise MessagingError(400, f"{k} is too long")
            if v == "":
                continue                 # blank means keep what is saved
            if k in _NUMERIC_LISTS and not all(
                    p.strip().isdigit() for p in v.split(",") if p.strip()):
                raise MessagingError(400, f"{k} are numeric ids")
            if not spec[k] and not _LIST_OK.match(v):
                raise MessagingError(400, f"{k} has characters I will not store")
            vals[k] = v
        for k in clear:
            if k not in spec:
                raise MessagingError(400, f"unknown field {k}")
            vals.pop(k, None)
        if enabled is not None:
            cur["enabled"] = enabled
        view = self._view(pid, cur, telegram_live)
        if cur.get("enabled") and view["missing"]:
            raise MessagingError(
                400, "still needed: " + ", ".join(view["missing"]))
        self._save(d)
        return view

    def values(self, pid: str) -> dict:
        """The stored fields for one platform, secrets included.

        Callers that send need the token; the API never returns it. Nothing
        here logs the result.
        """
        cur = self._load().get(pid) or {}
        return dict(cur.get("fields") or {})

    def secret(self, pid: str, key: str) -> str:
        """For a gateway that runs here. Never for an API response."""
        return str((self._load().get(pid) or {}).get("fields", {}).get(key) or "")
