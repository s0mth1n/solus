"""Status, diagnostics export and the doctor self-check.

Everything here is read-only and safe to show in the app or attach to a bug
report: errors and config are passed through redact(), key VALUES never
appear (only env var names and whether they are set), and the doctor says
what is wrong and how to fix it without changing anything."""
import json
import os
import platform
import re
import shutil
import socket
import sys
import time

from . import buildinfo
from .redact import redact

ERR_WORDS = ("error", "fail", "exception", "timeout", "denied", "crash")
LOG_TAIL_BYTES = 200_000


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


_PATH = re.compile(r"(?:[A-Za-z]:)?(?:/[^\s/\"']+){2,}")


def _short_err(v) -> str:
    """A short, redacted error text with file paths and URLs removed."""
    t = redact(str(v or ""))
    t = re.sub(r"\b[a-z][a-z0-9+.-]*://\S+", "<url>", t, flags=re.I)
    return _PATH.sub("<path>", " ".join(t.split()))[:80]


def last_errors(app, limit: int = 10) -> list:
    """Most recent error-like trace events, newest first. Only the event
    name, the task id, ok, the error class and a short redacted error:
    never titles, tool arguments, paths or message text."""
    path = getattr(app, "_log_path", "")
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - LOG_TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        name = str(ev.get("event", ""))
        err = ev.get("err", ev.get("error", ""))
        blob = (name + " " + str(err)).lower()
        if ev.get("ok") is False or any(w in blob for w in ERR_WORDS):
            row = {"ts": ev.get("ts"), "event": name[:60]}
            if isinstance(ev.get("id", ev.get("task")), int):
                row["id"] = ev.get("id", ev.get("task"))
            if "ok" in ev:
                row["ok"] = bool(ev["ok"])
            if err:
                row["err_class"] = re.split(r"[:\s(]", str(err).strip(),
                                            1)[0][:40]
                row["err"] = _short_err(err)
            out.append(row)
            if len(out) >= limit:
                break
    return out


def _sandbox_state() -> dict:
    """Is the shell sandboxed on this host, and is that required?"""
    try:
        from . import shellrun
        ok = bool(shellrun.bwrap_available())
    except Exception:  # noqa: BLE001
        ok = False
    return {"bubblewrap": ok,
            "shell_sandboxed": ok,
            "required": shellrun_requires() if ok or True else False,
            "workspace_root": _ws_root()}


def shellrun_requires() -> bool:
    import os as _os
    return str(_os.environ.get("SOLUS_REQUIRE_SANDBOX", "")).strip().lower() \
        in ("1", "true", "yes", "on")


def _ws_root() -> str:
    try:
        from . import shellrun
        return shellrun.workspace_root()
    except Exception:  # noqa: BLE001
        return ""


def status(app) -> dict:
    cfg = app.cfg
    data = cfg.data_dir
    running = [t for t, w in app.workers.items() if not w.done()]
    try:
        pending_tasks = app.store.db.execute(
            "SELECT COUNT(*) c FROM tasks WHERE status='running'"
        ).fetchone()["c"]
    except Exception:
        pending_tasks = None
    llm = app.llm
    return {
        "version": _version(),
        "build": buildinfo.sha(),
        "python": sys.version.split()[0],
        "platform": platform.system().lower(),
        "uptime_s": int(time.time() - getattr(app, "_boot_ts", time.time())),
        # AN UNSANDBOXED INSTANCE MUST BE VISIBLE (main 12-12, item B): the
        # only mention used to be a preflight note that exits 0, so a deploy
        # passed without anyone knowing the shell had no sandbox.
        "sandbox": _sandbox_state(),
        "paused": app.paused,
        "providers": llm.provider_states(),
        "pinned": llm.pinned(),
        "last_served": getattr(llm, "last_served", None),
        "queue": {"running_workers": len(running),
                  "waiting_for_slot": len(getattr(app, "_waiting", ())),
                  "tasks_running": pending_tasks,
                  "worker_slots": getattr(app, "n_workers", None),
                  "pending_approvals": len(
                      getattr(app, "pending_approvals", {}))},
        "storage": {"db_bytes": _size(os.path.join(data, "solus.db")),
                    "log_bytes": _size(os.path.join(data, "log.jsonl")),
                    "disk_free_bytes": _free(data)},
        "heartbeat_minutes": cfg.heartbeat_minutes,
        "last_errors": last_errors(app),
    }


def _version() -> str:
    from .appapi import VERSION
    return VERSION


def _free(path: str):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _bound_hosts(api):
    """Addresses the app API socket is really bound to (what matters, not
    what the config says). None when the server object is not inspectable."""
    srv = getattr(api, "_server", None)
    if srv is None:
        return None
    try:
        return sorted({sk.getsockname()[0] for sk in srv.sockets})
    except Exception:
        return None


def _port_open(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), 1.0).close()
        return True
    except OSError:
        return False


# secrets: readable by others is a failure
_PRIVATE_FILES = ("app_token", "arc_token", ".env", "secrets.json",
                  "secrets.key", "telegram_pairing.json")
# private data that nothing creates 0600 by default: a warning only
_PRIVATE_WARN = ("solus.db", "log.jsonl")


def _mode_ok(path: str) -> bool:
    try:
        return (os.stat(path).st_mode & 0o077) == 0
    except OSError:
        return True            # missing is not a permissions problem


def doctor(app) -> dict:
    """List of checks: level ok | warn | fail, a message, and the fix."""
    cfg = app.cfg
    checks = []

    def add(cid, level, msg, fix=""):
        checks.append({"id": cid, "level": level, "message": msg,
                       "fix": fix})

    # providers and keys
    unkeyed = cfg.unkeyed()
    if not cfg.any_usable():
        add("providers", "fail", "No provider can be used: none is enabled "
            "with a key.", "Set an API key env var for a provider, or enable "
            "a keyless one.")
    else:
        add("providers", "ok", "At least one provider is usable.")
    for p in unkeyed:
        add(f"key:{p.name}", "warn",
            f"Provider {p.name} is enabled but {p.api_key_env} is not set, "
            "so it is skipped.", f"Set {p.api_key_env} or disable {p.name}.")
    states = app.llm.provider_states()
    cool = [s["name"] for s in states if s["state"] == "cooldown"]
    if cool and len(cool) == sum(1 for s in states if s["state"] != "disabled"):
        add("cooldown", "warn", "Every enabled provider is cooling off "
            "after errors.", "Wait, or check the keys and quotas.")
    # heartbeat
    if cfg.heartbeat_minutes <= 0:
        add("heartbeat", "warn", "Heartbeat is off, so Solus never checks in "
            "or reviews things by itself.",
            "Set heartbeat_minutes (for example 60) in config.")
    else:
        add("heartbeat", "ok", f"Heartbeat every {cfg.heartbeat_minutes} min.")
    # backups (survey 12): no snapshot, or none in the last 8 days
    try:
        snaps = sorted(
            f for f in os.listdir(os.path.join(cfg.data_dir, "backups"))
            if f.startswith("solus-") and f.endswith(".db"))
    except OSError:
        snaps = []
    if not snaps:
        add("backup", "warn", "No backup snapshots yet; the weekly job "
            "makes the first one.", "Keep the weekly_backup job enabled.")
    else:
        stamp = snaps[-1][len("solus-"):-len(".db")]
        try:
            age = time.time() - time.mktime(
                time.strptime(stamp, "%Y%m%d-%H%M%S"))
        except ValueError:
            age = 8 * 86400 + 1
        if age > 8 * 86400:
            add("backup", "warn", f"No recent backup: the newest snapshot "
                f"is {stamp[:8]}.", "Check the weekly_backup job.")
        else:
            add("backup", "ok", f"Newest backup {stamp[:8]}, "
                f"{len(snaps)} kept.")
    # activity (survey 16): the last 7 days from the daily rollup
    try:
        from . import rollup
        add("activity", "ok", rollup.summary(app.store, 7))
    except Exception:
        pass
    # front door and bind
    if not cfg.app_api and not cfg.telegram_enabled:
        add("front_door", "fail", "No front door is enabled.",
            "Turn on services.app_api or set up Telegram.")
    api = getattr(app, "appapi", None)
    if api is not None:
        bound = _bound_hosts(api)
        loop = ("127.0.0.1", "::1")
        if bound is not None and not bound:
            add("app_bind", "warn", "The app API is not listening yet.")
        elif any(h not in loop for h in (bound if bound is not None
                                         else [getattr(api, "host", "")])):
            shown = ", ".join(bound) if bound else api.host
            add("app_bind", "fail", f"The app API listens on {shown}, not "
                "loopback, so other devices can reach it.",
                "Bind to 127.0.0.1.")
        else:
            add("app_bind", "ok", "The app API is bound to loopback.")
    if cfg.telegram_on and not cfg.telegram_token:
        add("telegram_token", "warn", "Telegram is enabled but no bot token "
            "is set.", f"Set {cfg.telegram_token_env}.")
    # voice replies (survey 8): a local voice is the one that needs no key
    try:
        from . import tts as _tts
        have = _tts.engines(cfg)
        if "local" in have:
            add("voice", "ok", "Voice replies speak locally from "
                f"{_tts.local_dir(cfg)}.")
        elif have:
            add("voice", "warn", f"Voice replies use {have[0]}, which needs "
                "the network.", "Install the local voice: "
                "backend/scripts/get_voice.py, plus ffmpeg for the encoder.")
        else:
            add("voice", "warn", "No speech engine, so replies stay text.",
                "Run backend/scripts/get_voice.py and pip install sherpa-onnx, "
                "and install ffmpeg for the ogg/opus encoder.")
    except Exception:
        pass
    # phone accessibility bridge
    if cfg.phone_enabled:
        from . import phone
        host = getattr(app.phone, "host", phone.SOCK_HOST) if getattr(
            app, "phone", None) else phone.SOCK_HOST
        port = getattr(app.phone, "port", phone.SOCK_PORT) if getattr(
            app, "phone", None) else phone.SOCK_PORT
        if host not in ("127.0.0.1", "::1", "localhost"):
            add("accessibility_bind", "fail", f"The accessibility bridge is "
                f"set to {host}, not loopback.", "Use 127.0.0.1.")
        elif _port_open(host, port):
            add("accessibility", "ok", "The accessibility service answers on "
                "loopback.")
        else:
            add("accessibility", "warn", "Phone control is on but the "
                "accessibility service is not answering.",
                "Turn on the Solus accessibility service in Android "
                "settings.")
    # config pins: files the agent trusts at start-up
    mcp = getattr(app, "mcp", None)
    if mcp is not None and getattr(mcp, "locked", False):
        add("mcp_pin", "warn", "mcp.json is not approved (new or changed), "
            "so no MCP servers are running.",
            "Review it in the app and approve it.")
    elif mcp is not None:
        add("mcp_pin", "ok", "mcp.json matches the approved pin.")
    # secrets files readable by others
    for name in _PRIVATE_FILES:
        p = os.path.join(cfg.data_dir, name)
        if os.path.exists(p) and not _mode_ok(p):
            add(f"perm:{name}", "fail", f"{name} can be read by other users "
                "on this device.", f"chmod 600 {p}")
    for name in _PRIVATE_WARN:
        p = os.path.join(cfg.data_dir, name)
        if os.path.exists(p) and not _mode_ok(p):
            add(f"perm:{name}", "warn", f"{name} holds your data and other "
                "users on this device can read it.", f"chmod 600 {p}")
    try:
        if os.stat(cfg.data_dir).st_mode & 0o007:
            add("perm:data_dir", "warn", "The data folder is open to other "
                "users on this device.", f"chmod 700 {cfg.data_dir}")
    except OSError:
        pass
    # storage
    free = _free(cfg.data_dir)
    if free is not None and free < 200 * 1024 * 1024:
        add("disk", "warn", f"Only {free // (1024 * 1024)} MB free.",
            "Free some space.")
    db = _size(os.path.join(cfg.data_dir, "solus.db"))
    if db > 500 * 1024 * 1024:
        add("db_size", "warn", f"The database is {db // (1024 * 1024)} MB.",
            "Delete old history in the app.")
    if getattr(app, "paused", False):
        add("paused", "warn", "Automatic work is paused.",
            "Resume from the app.")
    levels = [c["level"] for c in checks]
    return {"ok": "fail" not in levels,
            "summary": {"fail": levels.count("fail"),
                        "warn": levels.count("warn"),
                        "ok": levels.count("ok")},
            "checks": checks}


def _bare_url(u: str) -> str:
    """scheme://host[:port]/path only: no userinfo, query or fragment."""
    from urllib.parse import urlsplit
    try:
        x = urlsplit(u or "")
        host = x.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{x.port}" if x.port else ""
        return f"{x.scheme}://{host}{port}{x.path}"[:200]
    except ValueError:
        return "<unparseable>"


def _mask_config(cfg) -> dict:
    return {
        "providers": [{"name": p.name, "model": p.model,
                       "enabled": p.enabled, "key_env": p.api_key_env,
                       "key_set": bool(p.api_key() or p.keyless),
                       "base_url": _bare_url(p.base_url)}
                      for p in cfg.providers],
        "heartbeat_minutes": cfg.heartbeat_minutes,
        "approval_mode": getattr(cfg, "approval_mode", None),
        "app_api": cfg.app_api, "telegram": cfg.telegram_enabled,
        "phone": cfg.phone_enabled,
        "max_workers": cfg.max_workers,
    }


def diagnostics(app) -> dict:
    """One JSON document for a bug report. No keys, tokens or message text."""
    return {"generated": time.time(), "status": status(app),
            "doctor": doctor(app), "config": _mask_config(app.cfg),
            "errors": last_errors(app, 50)}
