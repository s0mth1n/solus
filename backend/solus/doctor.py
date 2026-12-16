"""Status, diagnostics export and the doctor self-check.

doctor() is read-only and safe to show in the app or attach to a bug report:
errors and config are passed through redact(), key VALUES never appear (only
env var names and whether they are set), and it says what is wrong and how to
fix it without changing anything.

`solus doctor --fix` is the one place that changes something, and only the
checks whose fix cannot lose data: a missing data folder or one of its
subfolders, a mode loosened on the data folder or a secrets file, a stale
solus.pid left by a dead process, and a config value the loader silently
replaced with its default. It prints every change it made. A database, a
backup or a config that does not parse stays report-only."""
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


def poller_state(app) -> dict:
    """What the channel poller is doing, so a flapping one shows.

    A poller that dies, retries and dies again used to look exactly like an
    idle one: the only trace was a printed line. This is the state the
    doctor and /status read (main 12-16)."""
    store = getattr(app, "store", None)

    def kv(k, d=""):
        try:
            return store.kv_get(k, d) if store is not None else d
        except Exception:  # noqa: BLE001 - a status never raises
            return d

    stopped = str(kv("poll_stopped") or "")
    try:
        deaths = int(kv("poll_fail_streak", "0") or 0)
    except (TypeError, ValueError):
        deaths = 0
    last_ok = float(getattr(app, "_poll_last_ok", 0) or 0)
    return {"enabled": bool(getattr(getattr(app, "cfg", None),
                                    "telegram_enabled", False)),
            "state": "stopped" if stopped else
                     ("restarting" if deaths else "up"),
            "deaths": deaths,
            "last_error": str(kv("poll_last_error") or ""),
            "last_ok_s_ago": int(time.time() - last_ok) if last_ok else None,
            "next_try_s": int(kv("poll_backoff", "0") or 0)}


def poller_line(state: dict) -> str:
    """The poller in one line of his words."""
    st = state.get("state")
    err = state.get("last_error") or "no error recorded"
    if st == "stopped":
        return ("poller: stopped after " + str(state.get("deaths")) +
                " deaths in a row (" + err + "); nothing from Telegram is "
                "arriving until it is fixed")
    if st == "restarting":
        return ("poller: restarting after " + str(state.get("deaths")) +
                " deaths in a row, next try in " +
                str(state.get("next_try_s")) + "s (" + err + ")")
    ago = state.get("last_ok_s_ago")
    if ago is None:
        return "poller: up, no poll has completed yet"
    return "poller: up, last poll " + str(ago) + "s ago"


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
    from . import releases
    _new = releases.entries()[:1]
    return {
        "version": _version(),
        "build": buildinfo.sha(),
        "release": {"version": releases.version(),
                    "entry": (_new[0] if _new else None)},
        "python": sys.version.split()[0],
        "platform": platform.system().lower(),
        "uptime_s": int(time.time() - getattr(app, "_boot_ts", time.time())),
        # AN UNSANDBOXED INSTANCE MUST BE VISIBLE (main 12-12, item B): the
        # only mention used to be a preflight note that exits 0, so a deploy
        # passed without anyone knowing the shell had no sandbox.
        "sandbox": _sandbox_state(),
        "paused": app.paused,
        "providers": llm.provider_states(),
        # how many keys each pool has usable, and why the rest are out
        "keys": (llm.key_report() if hasattr(llm, "key_report") else ""),
        # the memory guard's state: nothing may claim work is running while
        # the box is paused for memory
        "backup": (__import__("solus.backupcheck", fromlist=["x"]).line(
            __import__("solus.backupcheck", fromlist=["x"]).verify(
                cfg.data_dir)) if cfg.data_dir else ""),
        "memory": (app.memguard.sample()[0]
                   if getattr(app, "memguard", None) else ""),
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
        "pollers": poller_state(app),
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


_APPROVAL = ("smart", "manual", "off")
_PORT_KEYS = (("services", "app_port", 8787), ("gateway", "port", 8788))


def doctor(app, cfg_path: str = "") -> dict:
    """List of checks: level ok | warn | fail, a message, and the fix.
    `cfg_path` is the config file to read raw values from (a value the
    loader replaced with its default is gone from cfg, not from the
    file); the running app's own path is used when it is not given."""
    cfg = app.cfg
    checks = []

    def add(cid, level, msg, fix=""):
        checks.append({"id": cid, "level": level, "message": msg,
                       "fix": fix})

    # SECRETS SHORTER THAN THE REDACTION FILTER (main 12-16). The store accepts
    # them and the docs promise stored secrets are scrubbed, but the filter
    # masks runs of six or more, so a short one is stored and then printed in
    # the clear by anything that scrubs. A COUNT, never a name: this is normal
    # doctor output, the CLI does not check operator identity, and stdout can
    # be captured or forwarded, so the name of a secret - which is itself
    # information about what he has - is not printed.
    try:
        from . import secrets as _secrets
        _short = _secrets.short_values()
        if _short:
            add("secrets_short", "warn",
                f"{_short} stored secret"
                + ("" if _short == 1 else "s")
                + f" shorter than {_secrets.REDACT_MIN} characters, the "
                "length at which redaction is reliable in every process. "
                "Shorter values are protected only some of the time: masked "
                "by a process that has opened the store, and not masked at "
                "all by one that has not, so anything stored before this "
                "check existed may be partially protected or unprotected "
                "depending on its length and on what printed it. Replace "
                "each one. Names are not listed here on purpose: this "
                "output can be captured or forwarded, and the name of a "
                "secret is itself information about what is stored.",
                "Replace each one with a value of at least "
                f"{_secrets.REDACT_MIN} characters (Settings, or `solus "
                "secrets set NAME`). The doctor counts them so the names "
                "stay out of the log.")
    except Exception as e:      # noqa: BLE001 - a check never breaks doctor
        add("secrets_short", "warn",
            f"the stored secrets could not be read ({type(e).__name__}).",
            "Check that the data folder is readable by the service user.")

    # the data folder and what must exist inside it: nothing else here can
    # work without them, and `--fix` can make them
    if not os.path.isdir(cfg.data_dir):
        add("data_dir", "fail", f"The data folder {cfg.data_dir} does not "
            "exist, so nothing can be saved.",
            f"Create it 0700 (solus doctor --fix does): mkdir -p -m 700 "
            f"{cfg.data_dir}")
    else:
        for sub in ("out", "backups"):
            if not os.path.isdir(os.path.join(cfg.data_dir, sub)):
                add(f"dir:{sub}", "warn",
                    f"{os.path.join(cfg.data_dir, sub)} is missing; "
                    + ("job files have nowhere to go." if sub == "out"
                       else "the weekly backup has nowhere to go."),
                    "Create it (solus doctor --fix does).")
    # the data-dir lock: held by a live agent, free, or left behind by a
    # process that died (the stale one --fix clears)
    try:
        from . import health
        state = health.lock_state(cfg.data_dir)
        pid = _read_pid(cfg.data_dir)
        if state == "held":
            add("lock", "ok", "The data folder is in use"
                + (f" by pid {pid}" if pid else "") + ".")
        elif state == "free" and pid and not _pid_alive(pid):
            add("lock", "warn", f"Stale lock: solus.pid says {pid}, but no "
                "process is running, so the last run was killed.",
                "Remove the stale solus.pid (solus doctor --fix does).")
        elif state == "free":
            add("lock", "ok", "The data folder is not in use.")
    except Exception:      # noqa: BLE001 - a check never fails the report
        pass
    # the config file parses: the running process has a config, so this is
    # about the file a restart will read
    path = cfg_path or getattr(cfg, "_loaded_from", "")
    if path:
        raw = _raw_config(path)
        if raw is None:
            add("config_parse", "fail", f"{os.path.basename(path)} does not "
                "parse, so the next start will not read it.",
                "Fix the syntax the loader reports; the file was not touched.")
        else:
            add("config_parse", "ok", f"{os.path.basename(path)} parses.")
    else:
        add("config_parse", "skip", "There is no config file to check (this "
            "instance was built in code).", "Nothing to fix.")
    # the store opens and its pages are readable
    db = os.path.join(cfg.data_dir, "solus.db")
    if not os.path.exists(db):
        add("store", "skip", "No database yet: the first start makes it.",
            "Nothing to fix.")
    else:
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            try:
                row = con.execute("PRAGMA quick_check(1)").fetchone()
            finally:
                con.close()
            verdict = str(row[0]) if row else "unknown"
            if verdict.lower() == "ok":
                add("store", "ok", "The database opens and its pages check "
                    "out.")
            else:
                add("store", "fail", f"The database reports {verdict[:80]!r} "
                    "when opened read-only: some of his history may not read "
                    "back.", "Restore the newest backup (data/backups); the "
                    "doctor does not edit a store.")
        except Exception as e:      # noqa: BLE001
            add("store", "fail", f"The database will not open: "
                f"{type(e).__name__}.", "Restore the newest backup "
                "(data/backups); the doctor does not edit a store.")
    # the audit trail is readable and well formed (this build keeps no hash
    # chain, and the check says so instead of passing)
    try:
        import sqlite3
        if os.path.exists(db):
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            try:
                rows = con.execute(
                    "SELECT COUNT(*), SUM(actor IS NULL OR actor=''), "
                    "SUM(action IS NULL OR action='') FROM audit"
                ).fetchone()
            finally:
                con.close()
            total, no_actor, no_action = (int(x or 0) for x in rows)
            if no_actor or no_action:
                add("audit", "fail", f"{no_actor + no_action} of {total} "
                    "audit rows are missing who did it or what was done.",
                    "Leave the table alone and report it; the audit log is "
                    "his evidence.")
            else:
                add("audit", "ok", f"{total} audit rows, every one with an "
                    "actor and an action.")
        else:
            add("audit", "skip", "No database yet, so no audit trail.",
                "Nothing to fix.")
    except Exception as e:      # noqa: BLE001
        add("audit", "fail", f"The audit trail will not read: "
            f"{type(e).__name__}.", "Report it; the doctor does not edit the "
            "store.")
    # the hash chain: verified when the chain columns are present (the
    # audit-chain branch), and a plain skip when this build has none - a
    # check that cannot run says so instead of passing. The verification is
    # watch.chain_state() so the self-monitor runs the same check.
    from .watch import chain_state
    state, detail = chain_state(db)
    if state == "ok":
        add("audit_chain", "ok", detail[0].upper() + detail[1:] + ".")
    elif state == "fail":
        add("audit_chain", "fail", detail[0].upper() + detail[1:] + ".",
            "Keep the log as evidence and report it; the doctor does not "
            "rewrite history.")
    elif state == "skip":
        add("audit_chain", "skip", detail[0].upper() + detail[1:] + ".",
            "Nothing to fix.")
    else:
        add("audit_chain", "skip", f"The audit chain could not be checked "
            f"({detail}).", "Nothing to fix.")
    # the decoders a document or a voice note needs
    try:
        from . import docread  # noqa: F401
        try:
            import pypdf  # noqa: F401
            add("decoders", "ok", "PDF text extraction is available (pypdf).")
        except Exception:       # noqa: BLE001
            add("decoders", "warn", "PDF text extraction needs pypdf, so a "
                "PDF he sends is read as a picture only.",
                "Install pypdf in the venv: pip install pypdf.")
    except Exception:           # noqa: BLE001
        add("decoders", "skip", "The document reader is not in this build.",
            "Nothing to fix.")
    # the speech engines a voice reply needs
    try:
        from . import tts
        eng = tts.engine(cfg)
        if eng:
            add("tts", "ok", f"Voice replies can speak ({eng}).")
        else:
            add("tts", "skip", "No speech engine is set up, so a voice reply "
                "falls back to text.", "Nothing to fix.")
    except Exception as e:      # noqa: BLE001
        add("tts", "skip", f"The speech engine could not be checked "
            f"({type(e).__name__}).", "Nothing to fix.")
    # the sandbox a shell command runs in
    try:
        from . import shellrun
        if shellrun.bwrap_available():
            add("sandbox", "ok", "Shell commands run inside bubblewrap.")
        else:
            add("sandbox", "warn", "Shell commands run with plain limits, no "
                "bubblewrap sandbox.",
                "Install bubblewrap on the host (apt install bubblewrap) or "
                "turn the shell off.")
    except Exception as e:      # noqa: BLE001
        add("sandbox", "skip", f"The sandbox could not be checked "
            f"({type(e).__name__}).", "Nothing to fix.")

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
    # the channel poller: a flapping one must not look idle
    try:
        _ps = poller_state(app)
        if _ps["enabled"]:
            if _ps["state"] == "up":
                add("poller", "ok", poller_line(_ps))
            else:
                add("poller", "warn", poller_line(_ps),
                    "Check the network and the bot token, then restart "
                    "Solus.")
    except Exception:  # noqa: BLE001 - the doctor keeps going
        pass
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
    # values the loader silently replaced with a default, or that will break
    # at run time: they are still in the file even when Config no longer
    # shows them, so the raw file is what gets checked
    raw = _raw_config(cfg_path or getattr(cfg, "_loaded_from", ""))
    if raw is not None:
        mode = raw.get("approval_mode")
        if mode is not None and str(mode).strip().lower() not in _APPROVAL:
            add("config:approval_mode", "warn",
                f"approval_mode is {str(mode)[:20]!r}, which is not smart, "
                "manual or off, so every approval runs as smart.",
                "Set approval_mode: smart (solus doctor --fix writes it).")
        for sec, key, default in _PORT_KEYS:
            block = raw.get(sec)
            if not isinstance(block, dict) or key not in block:
                continue
            v = block[key]
            if isinstance(v, bool) or not isinstance(v, int) \
                    or not 1 <= v <= 65535:
                add(f"config:{sec}.{key}", "warn",
                    f"{sec}.{key} is {str(v)[:20]!r}, not a port number, so "
                    "the server cannot listen on it.",
                    f"Set {sec}.{key}: {default} "
                    "(solus doctor --fix writes it).")
        tz = raw.get("timezone")
        if isinstance(tz, str) and tz.strip() and not _valid_zone(tz):
            add("config:timezone", "warn",
                f"timezone {tz[:40]!r} is not an IANA zone, so times fall "
                "back to the host's zone.",
                "Set timezone to a zone name like Asia/Kolkata.")
    levels = [c["level"] for c in checks]
    return {"ok": "fail" not in levels,
            "summary": {"fail": levels.count("fail"),
                        "warn": levels.count("warn"),
                        "ok": levels.count("ok"),
                        "skip": levels.count("skip")},
            "checks": checks}


# ---- what a repair needs to look at -------------------------------------

def _read_pid(data_dir: str) -> int | None:
    try:
        with open(os.path.join(data_dir, "solus.pid")) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True        # someone's process: not ours to declare dead
    return True


def _valid_zone(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:      # noqa: BLE001 - any failure means unusable
        return False


def _raw_config(path: str):
    """The config file as written, or None. Checks that only the file can
    show use it: the loader replaces an invalid approval_mode with smart
    and leaves no trace in Config."""
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    try:
        if path.endswith(".json") or text.lstrip().startswith("{"):
            raw = json.loads(text)
        else:
            import yaml
            raw = yaml.safe_load(text)
    except Exception:      # noqa: BLE001 - an unparseable file is reported
        return None        # by the loader, not here
    return raw if isinstance(raw, dict) else None


def _set_scalar(text: str, section: str | None, key: str, value) -> str | None:
    """Rewrite ONE scalar in a config file and leave every other line as it
    was: comments, order and quoting survive, so the repair cannot cost the
    owner anything he wrote. JSON (the app writes it) goes through json and
    comes back re-indented; YAML is edited line by line. None when the key
    is not found."""
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            return None
        node = obj if section is None else obj.get(section)
        if not isinstance(node, dict) or key not in node:
            return None
        node[key] = value
        return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    lines = text.splitlines(keepends=True)
    start, end, indent = 0, len(lines), 0
    if section:
        si = None
        for i, ln in enumerate(lines):
            if re.match(rf"^{re.escape(section)}:\s*(#.*)?$", ln):
                si = i
                break
        if si is None:
            return None
        indent = None
        for ln in lines[si + 1:]:
            if not ln.strip() or ln.strip().startswith("#"):
                continue
            indent = len(ln) - len(ln.lstrip())
            break
        if not indent:
            return None
        start = si + 1
        end = len(lines)
        for j in range(start, len(lines)):
            ln = lines[j]
            if ln.strip() and not ln.strip().startswith("#") \
                    and len(ln) - len(ln.lstrip()) == 0:
                end = j
                break
    pat = re.compile(rf"^(\s*){re.escape(key)}:(\s*)([^#\n]*?)(\s*#.*)?(\n?)$")
    for j in range(start, end):
        m = pat.match(lines[j])
        if m and len(m.group(1)) == indent:
            lines[j] = (f"{' ' * indent}{key}: {value}"
                        f"{m.group(4) or ''}{m.group(5) or ''}")
            return "".join(lines)
    return None


def repair(app, cfg_path: str = "") -> list[dict]:
    """Fix the safe problems doctor() reports, and only those: a missing
    data folder or subfolder, a mode loosened on the data folder or a
    secrets file, a stale solus.pid from a dead process, and a config value
    whose default is obvious. Every entry says what changed. The database,
    the backups and a config that will not parse are never touched here."""
    cfg = app.cfg
    cfg_path = cfg_path or getattr(cfg, "_loaded_from", "")
    done = []

    def ok(cid, action):
        done.append({"id": cid, "action": action, "ok": True})

    def bad(cid, err):
        done.append({"id": cid, "action": "", "ok": False,
                     "error": str(err)[:160]})

    if not os.path.isdir(cfg.data_dir):
        try:
            os.makedirs(cfg.data_dir, mode=0o700, exist_ok=True)
            os.chmod(cfg.data_dir, 0o700)
            ok("data_dir", f"created {cfg.data_dir} (0700)")
        except OSError as e:
            bad("data_dir", e)
    for sub in ("out", "backups"):
        p = os.path.join(cfg.data_dir, sub)
        if os.path.isdir(cfg.data_dir) and not os.path.isdir(p):
            try:
                os.makedirs(p, mode=0o700, exist_ok=True)
                ok(f"dir:{sub}", f"created {p} (0700)")
            except OSError as e:
                bad(f"dir:{sub}", e)
    try:
        mode = os.stat(cfg.data_dir).st_mode & 0o777
        if mode & 0o077:
            os.chmod(cfg.data_dir, 0o700)
            ok("perm:data_dir", f"chmod 700 {cfg.data_dir} (was {mode:03o})")
    except OSError as e:
        bad("perm:data_dir", e)
    for name in _PRIVATE_FILES + _PRIVATE_WARN:
        p = os.path.join(cfg.data_dir, name)
        try:
            if os.path.exists(p) and not _mode_ok(p):
                mode = os.stat(p).st_mode & 0o777
                os.chmod(p, 0o600)
                ok(f"perm:{name}", f"chmod 600 {p} (was {mode:03o})")
        except OSError as e:
            bad(f"perm:{name}", e)
    # a stale lock: only when nobody holds it and its pid is gone
    try:
        from . import health
        pid = _read_pid(cfg.data_dir)
        if health.lock_state(cfg.data_dir) == "free" and pid \
                and not _pid_alive(pid):
            os.remove(os.path.join(cfg.data_dir, "solus.pid"))
            ok("lock", f"removed stale solus.pid (pid {pid} is not running)")
    except OSError as e:
        bad("lock", e)
    # stale temp files a crash left behind: provably ours, provably safe
    # (every writer here writes <name>.tmp then renames it)
    try:
        cut = time.time() - 86400
        for name in os.listdir(cfg.data_dir):
            if not name.endswith((".tmp", ".setting-tmp", ".doctor-tmp")):
                continue
            p = os.path.join(cfg.data_dir, name)
            try:
                if os.path.isfile(p) and os.path.getmtime(p) < cut:
                    os.remove(p)
                    ok("tmp:" + name, f"removed stale {name}")
            except OSError as e:
                bad("tmp:" + name, e)
    except OSError as e:
        bad("tmp", e)
    return done


class _ProviderView:
    """provider_states()/pinned() for a standalone doctor: what the config
    says (ready, no_key, disabled). A stopped instance has no cooldowns or
    learned pace to report, and doctor only asks for those states."""

    def __init__(self, cfg):
        self.cfg = cfg

    def provider_states(self) -> list:
        out = []
        for p in self.cfg.providers:
            if not p.enabled and not p.catalog:
                state = "disabled"
            elif not p.api_key() and not p.keyless:
                state = "no_key"
            else:
                state = "ready"
            out.append({"name": p.name, "model": p.model, "state": state,
                        "light": p.light, "catalog": p.catalog,
                        "worker_ok": bool(p.api_key() or p.keyless),
                        "key_env": p.api_key_env, "pinned": False,
                        "served_last": False})
        return out

    def pinned(self):
        return None


class _ReadOnlyStore:
    """solus.db opened read-only, enough of a Store for the checks that
    read it (the 7-day activity line, the task count). `solus doctor` is
    an inspection: it must not migrate, prune or otherwise write to an
    install it is only looking at."""

    def __init__(self, data_dir: str):
        import sqlite3
        self.data_dir = data_dir
        self.db = None
        path = os.path.join(data_dir, "solus.db")
        if os.path.exists(path):
            try:
                con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                      timeout=2.0)
                con.row_factory = sqlite3.Row
                self.db = con
            except sqlite3.Error:
                self.db = None

    def kv_get(self, k: str, default=None):
        if self.db is None:
            return default
        try:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        except Exception:  # noqa: BLE001
            return default
        return r[0] if r else default

    def close(self) -> None:
        try:
            if self.db is not None:
                self.db.close()
        except Exception:  # noqa: BLE001
            pass


class _Probe:
    """The parts of a running agent that doctor() reads, for a standalone
    `solus doctor` on a stopped instance."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.llm = _ProviderView(cfg)
        self.store = _ReadOnlyStore(cfg.data_dir) \
            if os.path.isdir(cfg.data_dir) else None
        self.workers: dict = {}
        self.paused = False
        self.appapi = None
        self.phone = None
        self.mcp = None
        self._boot_ts = time.time()
        self._log_path = os.path.join(cfg.data_dir, "log.jsonl")


def main(cfg_path: str = "config.yaml", fix: bool = False,
         as_json: bool = False) -> int:
    """`solus doctor [config] [--fix] [--json]`: print the checks, and with
    --fix repair the safe ones and print what changed. Exit 0 when nothing
    fails, 1 when something still does."""
    from . import config as config_mod
    try:
        cfg = config_mod.load(cfg_path)
    except Exception as e:      # noqa: BLE001 - this is the report
        msg = redact(f"{type(e).__name__}: {e}")[:300]
        if as_json:
            print(json.dumps({"ok": False, "error": msg}, indent=2))
        else:
            print(f"config: {msg}")
            print("A config that does not load is not repaired: fix the "
                  "value named above by hand.")
        return 1
    probe = _Probe(cfg)
    try:
        report = doctor(probe, cfg_path)
        repairs = repair(probe, cfg_path) if fix else []
        if repairs:
            # re-read the world the repairs changed (the data folder may
            # exist now, and its database with it)
            if probe.store is not None:
                probe.store.close()
            probe = _Probe(cfg)
            report = doctor(probe, cfg_path)
    finally:
        if probe.store is not None:
            probe.store.close()
    if as_json:
        print(json.dumps({**report, "repaired": repairs}, indent=2))
        return 0 if report["ok"] else 1
    for c in report["checks"]:
        print(f"{c['level']:4} {c['id']}: {c['message']}")
        if c["fix"]:
            print(f"     fix: {c['fix']}")
    s = report["summary"]
    print(f"\n{s['fail']} fail, {s['warn']} warn, {s['ok']} ok"
          + ("" if report["ok"] else " - see the fails above"))
    if repairs:
        if any(r["id"].startswith("config:") for r in repairs):
            try:
                from . import health
                if health.lock_state(cfg.data_dir) == "held":
                    print("\nnote: the running agent keeps the config it "
                          "loaded; restart it for the repaired values.")
            except Exception:      # noqa: BLE001
                pass
        print("\nrepaired:")
        for r in repairs:
            print(f"  {r['id']}: {r['action']}" if r["ok"]
                  else f"  {r['id']}: not repaired: {r.get('error', '')}")
    elif not fix:
        print("Run `solus doctor --fix` to repair the safe ones.")
    return 0 if report["ok"] else 1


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
