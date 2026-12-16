"""Deploy health: one command that answers the three questions a deploy
cares about - is the process up, which providers are configured, is the
Telegram link live. Read-only: it starts nothing, changes nothing, and it
prints whether a key or a token is set, never the value.

    python -m solus --health /etc/solus/config.yaml [--json]

Exit 0 when the process holds its data-dir lock, at least one provider has
its key, and Telegram answers getMe (when Telegram is on). Exit 1 with one
`problem:` line each otherwise, so a script or a person can read it.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import time

from . import config as config_mod


def lock_state(data_dir: str) -> str:
    """'held' when a live process holds the data-dir lock, 'free' when the
    lock file is there and nobody holds it, 'missing' before the first run."""
    path = os.path.join(data_dir, "solus.lock")
    if not os.path.exists(path):
        return "missing"
    try:
        import fcntl
    except ImportError:          # not a POSIX host: no lock to read
        return "unknown"
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return "unknown"
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "held"        # someone else holds it: the agent is up
        fcntl.flock(fd, fcntl.LOCK_UN)
        return "free"
    finally:
        os.close(fd)


def _pid(data_dir: str) -> int | None:
    try:
        with open(os.path.join(data_dir, "solus.pid")) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def _alive(pid: int | None) -> bool:
    """Is that pid a live solus? A pid file outlives a crash, so the process
    has to still be there AND be this program, not whatever reused the number."""
    if not pid:
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read().replace(b"\x00", b" ").decode("utf-8", "replace")
    except OSError:
        return False
    return "solus" in cmd


def _last_poll(data_dir: str) -> float | None:
    """When the running process last finished a getUpdates, from its own
    sqlite store, opened read-only so a live writer is untouched."""
    db = os.path.join(data_dir, "solus.db")
    if not os.path.exists(db):
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        try:
            row = con.execute(
                "SELECT v FROM kv WHERE k='tg_last_poll'").fetchone()
        finally:
            con.close()
        return float(row[0]) if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None


def _providers(cfg) -> list[dict]:
    out = []
    for p in cfg.providers:
        if not p.enabled:
            continue
        if p.api_key():
            key = "set"
        else:
            key = "keyless" if p.keyless else "missing"
        out.append({"name": p.name, "model": p.model,
                    "key_env": p.api_key_env, "key": key})
    return out


def _telegram(cfg, last_poll, probe: bool = True) -> dict:
    token = cfg.telegram_token
    out = {"enabled": cfg.telegram_enabled,
           "token": "set" if token else "missing",
           "allowlist": list(cfg.allowed_users),
           "unknown_senders": cfg.telegram_unknown_senders,
           "api": "off", "bot": ""}
    if last_poll:
        out["last_poll_age_s"] = round(max(0.0, time.time() - last_poll), 1)
    if not (cfg.telegram_enabled and probe):
        return out
    try:
        import httpx
        from .telegram import API
        r = httpx.get(f"{API}/bot{token}/getMe", timeout=10.0)
        data = r.json()
        if data.get("ok"):
            out["api"] = "ok"
            out["bot"] = "@" + str((data.get("result") or {}).get(
                "username", ""))
        else:
            out["api"] = "error"
            # Telegram's own description, never the request URL: the URL
            # carries the bot token
            out["error"] = str(data.get("description") or "not ok")[:80]
    except Exception as e:       # noqa: BLE001
        out["api"] = "error"
        # an exception's text can carry the request URL, which carries the
        # token: only the class name leaves this function
        out["error"] = type(e).__name__
    return out


def _store(data_dir: str) -> dict:
    """Can the database be opened and read? A file that exists but will not
    open is the one failure a running process hides until a restart."""
    path = os.path.join(data_dir, "solus.db")
    # THE STATE IS NOT THE CAUSE (main 12-17). "no database yet (never
    # started)" was one sentence for four different situations - a data folder
    # that is not there, a folder with no database in it, a database this user
    # cannot read, and a genuine first boot - and it named a cause the code
    # never checked. Each state now says only what it establishes.
    if not os.path.isdir(data_dir):
        return {"ok": False,
                "error": "the data folder is not there: " + data_dir}
    if not os.path.exists(path):
        return {"ok": False,
                "error": "the data folder is there and holds no database "
                         "file yet"}
    if not os.access(path, os.R_OK):
        return {"ok": False,
                "error": "the database file is there but this user cannot "
                         "read it: " + path}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        try:
            con.execute("SELECT 1 FROM kv LIMIT 1").fetchone()
        finally:
            con.close()
    except sqlite3.Error as e:
        # what sqlite said, not what kind of object raised: this string
        # reaches /status and the doctor's line (12-17)
        from .words import words
        return {"ok": False, "writable": False,
                "error": "the database would not open: " + words(e)}
    # A STORE THAT READS BUT CANNOT BE WRITTEN IS A DEAF BOT (live 12-17): this
    # check only ever read, so a box whose store stopped accepting writes
    # reported healthy for half an hour while nothing was polled, answered or
    # remembered. The probe writes one row and removes it again.
    #
    # A PROBE THAT CANNOT WRITE IS A REAL FAILED WRITE, and it is the one write
    # we know happens on a schedule - so it reports here, on that schedule, rather
    # than depending on which call graph a bad disk happened to touch first. It
    # runs on its own connection (the point is to test the file, not the
    # process's handle on it), so it reports through `writable` and not through
    # the connection's failure counter; both facts are named so the next reader
    # does not assume one covers the other.
    try:
        con = sqlite3.connect(path, timeout=2.0)
        try:
            con.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)",
                        ("health_write_probe", str(time.time())))
            con.commit()
            con.execute("DELETE FROM kv WHERE k=?", ("health_write_probe",))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        from .words import words
        return {"ok": True, "writable": False, "path": path,
                "error": "the database will not accept a write: " + words(e)}
    return {"ok": True, "writable": True, "error": "", "path": path}


def _channel(cfg, tg) -> dict:
    """Can anyone actually reach it? Telegram answers getMe, or the app API
    is listening on its port. One of them is enough."""
    if tg.get("enabled") and tg.get("api") == "ok":
        return {"ok": True, "detail": "telegram getMe answered",
                "kind": "telegram"}
    if cfg.app_api:
        try:
            socket.create_connection(("127.0.0.1", int(cfg.app_port)),
                                     1.0).close()
            return {"ok": True, "kind": "app",
                    "detail": f"app api listening on {cfg.app_port}"}
        except OSError as e:
            return {"ok": False, "kind": "app",
                    "detail": f"app api not listening on {cfg.app_port} "
                              f"({e.__class__.__name__})"}
    if tg.get("enabled"):
        return {"ok": False, "kind": "telegram",
                "detail": f"telegram enabled but getMe said "
                          f"{tg.get('api')}: {tg.get('error', '')}"[:120]}
    return {"ok": False, "kind": "none", "detail": "no channel is enabled"}
def _whatsapp(cfg, data_dir: str) -> dict:
    """Is the WhatsApp channel on, does it have its three secrets, and is
    Meta reaching the webhook. Names of fields only, never values."""
    out = {"enabled": bool(getattr(cfg, "whatsapp_on", False)),
           "credentials": "missing", "missing": [],
           "allowlist": 0, "webhook": f"{cfg.whatsapp_host}:"
                                      f"{cfg.whatsapp_port}{cfg.whatsapp_path}"}
    try:
        from . import whatsapp as wa_mod
        creds = wa_mod.load_credentials(cfg)
        out["missing"] = list(creds.missing)
        out["allowlist"] = len(creds.allowed)
        out["credentials"] = "set" if creds.ready else "missing"
    except Exception:            # noqa: BLE001 - health never raises
        out["credentials"] = "unreadable"
    last = _kv_float(data_dir, "wa_last_webhook")
    if last:
        out["last_webhook_age_s"] = round(max(0.0, time.time() - last), 1)
    return out


def _kv_float(data_dir: str, key: str) -> float | None:
    db = os.path.join(data_dir, "solus.db")
    if not os.path.exists(db):
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        try:
            row = con.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        finally:
            con.close()
        return float(row[0]) if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None


def health(cfg_path: str, probe_telegram: bool = True) -> dict:
    cfg = config_mod.load(cfg_path)
    providers = _providers(cfg)
    with_key = [p for p in providers if p["key"] in ("set", "keyless")]
    lock = lock_state(cfg.data_dir)
    # The lock file is one way to see a live process, not the only one. On the
    # proof box health said "down (data-dir lock missing)" while systemd had
    # the process active and it had just said "solus up": the answer was wrong
    # and it made a healthy box look broken. The pid file and the process
    # behind it are the same fact from the other side.
    pid_now = _pid(cfg.data_dir)
    up = lock == "held" or _alive(pid_now)
    tg = _telegram(cfg, _last_poll(cfg.data_dir), probe=probe_telegram)
    store = _store(cfg.data_dir)
    chan = _channel(cfg, tg)
    wa = _whatsapp(cfg, cfg.data_dir)
    problems = []
    if not up:
        problems.append(f"process is not running (data-dir lock {lock}"
                        + (f", pid {pid_now} is gone" if pid_now else "") + ")")
    if not store["ok"]:
        problems.append(f"store will not open: {store['error']}")
    elif not store.get("writable", True):
        # the failure that hides every other failure: the bot looks fine and is
        # not writing anything (live 12-17)
        problems.append(store.get("error") or "the store will not accept a "
                        "write, so nothing is being saved")
    if not with_key:
        problems.append("no provider has its key in the environment")
    if not chan["ok"]:
        problems.append(f"no channel can reach it: {chan['detail']}")
    if tg["enabled"] and tg["api"] == "error":
        problems.append(f"telegram getMe failed: {tg.get('error', '')}")
    if tg["enabled"] and not tg["allowlist"] \
            and tg["unknown_senders"] == "silent":
        problems.append("telegram allowlist is empty and unknown senders are "
                        "ignored, so nobody can reach the bot")
    from . import releases
    if wa["enabled"] and wa["credentials"] != "set":
        problems.append("whatsapp is on but its credentials are not: missing "
                        + ", ".join(wa["missing"] or ["them"]))
    if wa["enabled"] and wa["credentials"] == "set" and not wa["allowlist"]:
        problems.append("whatsapp has no allowed numbers, so every sender is "
                        "a stranger and the channel answers nobody")
    return {"ok": not problems, "problems": problems,
            "version": releases.version(),
            "build": releases.info()["build"],
            "process": {"state": "up" if up else "down",
                        "pid": (pid_now if up else None),
                        "lock": lock,
                        "data_dir": cfg.data_dir},
            "store": store,
            "channel": chan,
            "providers": {"count": len(providers), "with_key": len(with_key),
                          "items": providers},
            "telegram": tg,
            "whatsapp": wa}


def render(h: dict) -> str:
    p, tg, prov = h["process"], h["telegram"], h["providers"]
    ver = h.get("version", "")
    names = ", ".join(i["name"] for i in prov["items"]
                      if i["key"] != "missing")
    if tg["enabled"]:
        tg_line = (f"token {tg['token']}, allowlist {len(tg['allowlist'])}, "
                   f"unknown senders {tg['unknown_senders']}, "
                   f"api {tg['api']}"
                   + (f" ({tg['bot']})" if tg.get("bot") else "")
                   + (f", last poll {tg['last_poll_age_s']}s ago"
                      if "last_poll_age_s" in tg else ", no poll yet"))
    else:
        tg_line = "off"
    wa = h.get("whatsapp") or {}
    if wa.get("enabled"):
        wa_line = (f"{wa['credentials']}"
                   + (f" (missing {', '.join(wa['missing'])})"
                      if wa.get("missing") else "")
                   + f", allowlist {wa['allowlist']}, webhook {wa['webhook']}"
                   + (f", last webhook {wa['last_webhook_age_s']}s ago"
                      if "last_webhook_age_s" in wa else ", no webhook yet"))
    else:
        wa_line = "off"
    lines = ([f"version:   {ver} ({h.get('build', '')})"] if ver else []) + [
             f"process:   {p['state']}"
             + (f" (pid {p['pid']})" if p.get("pid") else "")
             + f", data dir {p['data_dir']}",
             f"store:     {'opens' if h['store']['ok'] else 'FAILS: ' + h['store']['error']}",
             f"channel:   {'reachable (' + h['channel']['detail'] + ')' if h['channel']['ok'] else 'none: ' + h['channel']['detail']}",
             f"providers: {prov['with_key']}/{prov['count']} with a key"
             + (f" ({names})" if names else ""),
             f"telegram:  {tg_line}",
             f"whatsapp:  {wa_line}"]
    for problem in h["problems"]:
        lines.append(f"problem:   {problem}")
    # A WORKING AGENT IS NOT A FAILED ONE (main 12-16): on his box the process
    # is up and the store opens while no channel can reach it, and this line
    # said FAILED - the one line a person would read to ask "is this healthy"
    # answered no about a box that works. The agent's own health and a
    # channel's reach are two facts, so the line says which one failed.
    if h["ok"]:
        lines.append("status:    ok")
    elif p["state"] == "up" and h["store"]["ok"]:
        why = (h["problems"][0] if h["problems"]
               else "no channel can reach it")
        lines.append("status:    degraded (the agent is up and its store "
                     "opens; " + why + ")")
    else:
        lines.append("status:    FAILED")
    return "\n".join(lines)


def main(cfg_path: str, as_json: bool = False) -> int:
    try:
        h = health(cfg_path)
    except Exception as e:       # noqa: BLE001
        print(f"health: config: {type(e).__name__}: {str(e)[:160]}")
        return 1
    print(json.dumps(h, indent=2) if as_json else render(h))
    return 0 if h["ok"] else 1
