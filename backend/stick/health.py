"""Deploy health: one command that answers the three questions a deploy
cares about - is the process up, which providers are configured, is the
Telegram link live. Read-only: it starts nothing, changes nothing, and it
prints whether a key or a token is set, never the value.

    python -m stick --health /etc/solus/config.yaml [--json]

Exit 0 when the process holds its data-dir lock, at least one provider has
its key, and Telegram answers getMe (when Telegram is on). Exit 1 with one
`problem:` line each otherwise, so a script or a person can read it.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import errno
import time

from . import config as config_mod


def lock_state(data_dir: str) -> str:
    """'held' when a live process holds the data-dir lock, 'free' when the
    lock file is there and nobody holds it, 'missing' before the first run,
    and 'unlocked <reason>' when the filesystem would not let the store take
    it at all.

    ONE ANSWER FOR THE WHOLE BOX (12-19): the read moved into dirlock, which
    is what takes the claim, so health and the doctor cannot report different
    things about the same file.
    """
    from . import dirlock
    return dirlock.state(data_dir)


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
    return "stick" in cmd or "solus" in cmd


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


def _kv_float(data_dir: str, key: str) -> float | None:
    raw = _kv_str(data_dir, key)
    try:
        return float(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _fd_identity(data_dir: str, pid: int | None) -> dict:
    """Is the running agent writing to the file that is on disk?

    THE INCIDENT'S OWN STATE IS WHY THIS COMPARES INODES, NOT FRESHNESS (main
    12-17): on the box the path solus.db-wal was a NEW, EMPTY file whose mtime
    was frozen at 23:50:28, because the agent was writing into the deleted
    inode it still held open. Both halves of a freshness test were stale, so a
    freshness test said "not orphaned" while every write the agent made went
    nowhere. The descriptor and the path are what differ, and that reading is
    true in both cases: a target that resolves to " (deleted)", or a
    descriptor whose inode is not the inode at that path.

    Read-only, and it says nothing when it cannot look: `checked` False means
    this process could not read the agent's descriptors, not that the store is
    fine.
    """
    out = {"orphaned": False, "targets": [], "checked": False}
    if not pid:
        return out
    want = os.path.join(data_dir, "solus.db")
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return out
    out["checked"] = True
    for fd in fds:
        link = f"/proc/{pid}/fd/{fd}"
        try:
            tgt = os.readlink(link)
        except OSError:
            continue
        deleted = tgt.endswith(" (deleted)")
        base = tgt[:-len(" (deleted)")] if deleted else tgt
        if base != want and not base.startswith(want + "-"):
            continue
        if deleted:
            out["targets"].append(base + " (deleted)")
            continue
        try:
            if os.stat(link).st_ino != os.stat(base).st_ino:
                out["targets"].append(base)
        except OSError:
            continue
    out["targets"] = sorted(set(out["targets"]))
    out["orphaned"] = bool(out["targets"])
    return out


def _holders(data_dir: str, owner_pid: int | None = None) -> dict:
    """Who has the store's files open right now, named.

    A fuser-style scan of /proc: every process's descriptors, read as links,
    kept when the target is the database or one of its two sides. This is what
    health could not say on 12-18 - it caught the fault exactly and then said
    "who removes them is not yet named", which is true of a process that has
    exited and useless to the operator standing in front of the box.

    It names holders, not culprits: having the file open is not evidence of
    removing it. What it does establish is whether anything else has the store
    open now, and how much of /proc this user could actually read - which is
    what separates "nobody has it" from "nothing was looked at".
    """
    out = {"checked": False, "scanned": 0, "unreadable": 0,
           "holders": [], "others": [], "own": []}
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    out["checked"] = True
    want = os.path.join(data_dir, "solus.db")
    seen = set()
    for p in pids:
        try:
            fds = os.listdir(f"/proc/{p}/fd")
        except OSError:
            out["unreadable"] += 1
            continue
        out["scanned"] += 1
        pid = int(p)
        for fd in fds:
            try:
                tgt = os.readlink(f"/proc/{p}/fd/{fd}")
            except OSError:
                continue
            deleted = tgt.endswith(" (deleted)")
            base = tgt[:-len(" (deleted)")] if deleted else tgt
            if base != want and not base.startswith(want + "-"):
                continue
            if (pid, base) in seen:
                continue
            seen.add((pid, base))
            comm = ""
            try:
                with open(f"/proc/{p}/comm") as f:
                    comm = f.read().strip()[:40]
            except OSError:
                pass
            rec = {"pid": pid, "comm": comm, "target": base,
                   "deleted": deleted}
            out["holders"].append(rec)
            (out["own"] if pid == owner_pid else out["others"]).append(rec)
    return out


def _who_removed(holders: dict, owner_pid: int | None) -> str:
    """Who holds the store now, or what was looked at when nobody does.

    A CHECK THAT CANNOT NAME THE PROCESS CAN STILL NAME ITS SEARCH (main
    12-18). The old sentence said the remover was "not yet named" and stopped
    there, which leaves an operator unable to tell a live second writer from a
    long-gone one.
    """
    if not holders.get("checked"):
        return ("who removed them is not known: this process could not read "
                "/proc, so nothing was looked at")
    scanned = int(holders.get("scanned") or 0)
    blind = int(holders.get("unreadable") or 0)
    checked = (f"checked the open files of {scanned} processes"
               + (f" ({blind} could not be read by this user)" if blind
                  else ""))
    others = holders.get("others") or []
    if others:
        who = ", ".join(
            f"pid {o['pid']}" + (f" ({o['comm']})" if o.get("comm") else "")
            + f" has {o['target']} open"
            + (" (deleted)" if o.get("deleted") else "")
            for o in others[:3])
        more = (f", and {len(others) - 3} more" if len(others) > 3 else "")
        return ("who removed them is not certain, but another process has the "
                "store open now: " + who + more + ". " + checked
                + ", so this is every holder there is.")
    own = (f"the only holder is this agent's own pid {owner_pid}"
           if owner_pid else "nothing else holds it")
    return ("who removed them: nothing else has the store open. "
            + checked + ", and " + own + ", so the process that removed "
            "them has exited and cannot be named from here")


def orphans_unannounced(data_dir: str) -> list:
    """The kept WALs nothing has told him about, read from the directory.

    One read, used by two callers that must agree: health's problem list, and
    the pulse, which runs whether or not anyone asks health (main 12-19). An
    orphan that is only reported when somebody happens to ask is silent for
    exactly as long as nobody asks, and on the box that was five hours.
    """
    try:
        return list(_orphans(data_dir).get("unrecorded") or [])
    except Exception:      # noqa: BLE001 - a scan never stops the caller
        return []


def _orphans(data_dir: str) -> dict:
    """Orphan WALs kept under data/orphans/, and whether each has a record.

    THE FILE IS THE EVIDENCE, NOT THE RECORD (12-19). An orphan file exists
    because some process copied it out of a deleted inode; the log line and
    the kv record were later steps that process might not have survived. On
    the box one was created at 20:14:07 and nothing said so anywhere, so the
    files are read first here and the record is only used to explain them.
    """
    out = {"count": 0, "bytes": 0, "files": [], "unrecorded": []}
    d = os.path.join(data_dir, "orphans")
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    rec_kv = _incident(data_dir)
    rec_ts = float(rec_kv.get("ts") or 0)
    for name in names:
        if name.endswith((".json", ".part")):
            continue
        path = os.path.join(d, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        side = path + ".json"
        side_rec = {}
        if os.path.exists(side):
            try:
                with open(side, encoding="utf-8") as fh:
                    side_rec = json.load(fh) or {}
            except (OSError, ValueError):
                side_rec = {}
        row = {"file": name, "bytes": st.st_size,
               "at": time.strftime("%Y-%m-%dT%H:%M:%S",
                                   time.localtime(st.st_mtime)),
               "pid": side_rec.get("pid"),
               "recorded": bool(side_rec)}
        out["count"] += 1
        out["bytes"] += st.st_size
        out["files"].append(row)
        # no record beside it, or the store's own record is older than the
        # file: either way this orphan was never announced
        if not side_rec or st.st_mtime > rec_ts + 60:
            out["unrecorded"].append(row)
    return out


def _incident(data_dir: str) -> dict:
    """The last orphan incident the store itself recorded, if any."""
    raw = _kv_str(data_dir, "store_orphan_last")
    if not raw:
        return {}
    try:
        got = json.loads(raw)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _proc_start_wall(pid: int | None) -> float | None:
    """When this process started, in the wall clock the pulse is written in.

    /proc/uptime minus starttime from /proc/<pid>/stat is two clocks that do
    not have to agree. Inside a container carrying a time namespace they do
    not: measured on his VPS (12-17) the subtraction came out negative, the
    clamp in _proc_age_s turned it into 0.0, every process read as "up 0s" -
    and then every fresh pulse looked like a predecessor's, so health took the
    degraded path on a box that was writing pulses every 20 s. The
    /proc/<pid> directory carries the process's start in wall clock, which is
    the clock time.time() and alive_ts are in.
    """
    if not pid:
        return None
    try:
        return float(os.stat("/proc/%d" % int(pid)).st_ctime)
    except (OSError, ValueError, TypeError):
        return None


def _proc_age_s(pid: int | None) -> float | None:
    """How long this process has been up, from that same wall clock.

    None when it cannot be read, which is not the same as zero.
    """
    start = _proc_start_wall(pid)
    if start is None:
        return None
    return max(0.0, time.time() - start)


def _pulse(data_dir: str, pid: int | None = None) -> dict:
    """The agent's own last write, and whether its descriptors agree with it.

    alive_ts is the agent's write every 20 s, so its age says whether anything
    is being saved. The inode comparison says whether those saves are reaching
    the files other processes read. When the second says no, the first is not
    evidence of a stopped loop: it is evidence of a store the agent can write
    to and nobody else can see.
    """
    out = {"alive_age_s": None, "wal_age_s": None, "orphaned": False,
           "targets": [], "checked": False, "process_age_s": None,
           "pulse_predates_process": False}
    _pid_here = pid if pid is not None else _pid(data_dir)
    start_wall = _proc_start_wall(_pid_here)
    out["process_age_s"] = (None if start_wall is None
                            else round(max(0.0, time.time() - start_wall), 1))
    alive = _kv_float(data_dir, "alive_ts")
    if alive:
        out["alive_age_s"] = round(max(0.0, time.time() - alive), 1)
    # A PULSE OLDER THAN THE PROCESS IS NOT THIS PROCESS'S (main 12-17): it is
    # the one the process before this left behind, and reporting it as "alive
    # Ns" says a fresh process has been idle for its predecessor's uptime.
    # The age is dropped rather than shown, and the fact is named.
    # THE COMPARISON IS BETWEEN TWO TIMESTAMPS (main 12-17): the pulse must be
    # newer than the moment this process started. Comparing ages with a
    # tolerance was the same question asked with a number that a wrong process
    # age could bend either way, and on a box whose age read 0 s it bent every
    # pulse into "the predecessor's".
    if alive and start_wall is not None and alive < start_wall:
        out["pulse_predates_process"] = True
        out["alive_age_s"] = None
    try:
        p = os.path.join(data_dir, "solus.db-wal")
        if os.path.exists(p):
            out["wal_age_s"] = round(
                max(0.0, time.time() - os.stat(p).st_mtime), 1)
    except OSError:
        pass
    out.update(_fd_identity(data_dir, pid if pid is not None else _pid(data_dir)))
    if out.get("orphaned"):
        # only when the fault is there: a healthy box pays nothing for this
        out["holders"] = _holders(data_dir, _pid_here)
    return out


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
                    "key_env": p.api_key_env, "key": key,
                    # A ZERO WINDOW IS NOT A BIG ONE (12-19): with no declared
                    # context the system message is never fitted, and nothing
                    # says so. Carried here so the providers line can.
                    "window": int(getattr(p, "context", 0) or 0)})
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
    from . import dirlock
    # A READ IS NOT A WRITER (main 12-19): health takes a shared claim, which
    # a running service's exclusive claim does not refuse. A backup reading a
    # live WAL and the doctor looking at a live box both keep working.
    try:
        _shared = dirlock.claim(data_dir, exclusive=False)
    except dirlock.StoreBusy:
        _shared = None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        try:
            con.execute("SELECT 1 FROM kv LIMIT 1").fetchone()
        finally:
            con.close()
    except sqlite3.Error as e:
        # what sqlite said, not what kind of object raised: this string
        # reaches /status and the doctor's line (12-17)
        dirlock.release(_shared)
        _shared = None
        from .words import words
        return {"ok": False, "writable": False,
                "error": "the database would not open: " + words(e)}
    dirlock.release(_shared)
    _shared = None
    # NEVER WRITE TO A STORE AN AGENT IS HOLDING (main 12-17): this probe used
    # to insert and delete a row on its own read-write connection against the
    # LIVE store. A read-write connection that closes can make SQLite run its
    # last-close checkpoint and unlink the -wal and -shm the running agent is
    # holding; the agent then writes into a deleted inode, invisible to this
    # process and lost at the next restart, and this check reports either a
    # box that is fine or loops that have stopped. So the probe only runs when
    # nothing holds the store: with an agent running, its own pulse (alive_ts,
    # every 20 s) is the write probe, and `_pulse` says whether those writes
    # are reaching the file. A store that reads and will not write is still
    # caught - by this probe when the box is down, and by the pulse when it is
    # up.
    _dir = dirlock.state(data_dir)
    if not _dir.startswith("unlocked"):
        # THE LOCK FILE MAY BE THE ONE THING THAT COULD NOT BE WRITTEN (12-19):
        # a lock file it may not open leaves no note in the file, so the store
        # records the reason in the kv and this is where it is picked up.
        try:
            _con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                   timeout=2.0)
            try:
                _row = _con.execute(
                    "SELECT v FROM kv WHERE k='store_dir_unlocked'").fetchone()
            finally:
                _con.close()
            if _row and _row[0]:
                _dir = "unlocked " + str(_row[0])
        except sqlite3.Error:
            pass
    if lock_state(data_dir) == "held":
        return {"ok": True, "writable": None, "path": path, "error": "",
                "dir_lock": _dir}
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
    return {"ok": True, "writable": True, "path": path, "error": ""}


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


def _kv_str(data_dir: str, key: str) -> str:
    db = os.path.join(data_dir, "solus.db")
    if not os.path.exists(db):
        return ""
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        try:
            row = con.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        finally:
            con.close()
        return "" if row is None or row[0] is None else str(row[0])
    except (sqlite3.Error, TypeError, ValueError):
        return ""


def _kv_prefix(data_dir: str, prefix: str) -> dict:
    db = os.path.join(data_dir, "solus.db")
    if not os.path.exists(db):
        return {}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = con.execute("SELECT k, v FROM kv WHERE k LIKE ?",
                               (prefix + "%",)).fetchall()
        finally:
            con.close()
        return {str(k)[len(prefix):]: ("" if v is None else str(v))
                for k, v in rows}
    except (sqlite3.Error, TypeError, ValueError):
        return {}


def _clock(cfg, ts: float) -> str:
    """A time he reads, not the box clock (the reschedule bug of 12-10)."""
    try:
        from .dates import fmt_in
        return fmt_in(getattr(cfg, "timezone", "") or "", float(ts), "%H:%M:%S")
    except Exception:            # noqa: BLE001 - health never raises
        return "an unknown time"


def _loops(cfg, data_dir: str) -> dict:
    """What the running agent's loop registry says, per loop.

    The registry itself is memory inside the agent, so the agent writes what
    it knows to the store (agent._loops_state_write) and this reads it. Three
    states, and the line has to tell them apart (main 12-17): a loop whose
    task is present is running, a loop whose task has ended is STOPPED with
    the time and the reason, and before the first boot there is no registry
    at all. Today's line read kv ages instead, so a deaf box said PULSE STALE
    and a climbing poll age: the symptom, never the loop.

    Read-only and guarded: a missing key, a store that will not open or a
    value that is not the shape expected all answer "no registry yet" rather
    than raising, because a health check that throws when a loop is missing
    is worse than a stale line."""
    out = {"known": False, "running": {}, "ended": {}, "stuck": {}, "at": None}
    try:
        raw = _kv_str(data_dir, "loops_state")
        if raw:
            state = json.loads(raw)
            running = dict(state.get("running") or {})
            out["running"] = {str(n): float(s or 0.0)
                              for n, s in running.items()}
            ended = {}
            for name, end in (state.get("ended") or {}).items():
                end = end if isinstance(end, dict) else {}
                at = float(end.get("at") or 0.0)
                ended[str(name)] = {
                    "at": at,
                    "at_str": _clock(cfg, at) if at else "an unknown time",
                    "age_s": (round(max(0.0, time.time() - at), 1)
                              if at else None),
                    "how": str(end.get("how") or ""),
                    "err": str(end.get("err") or "")[:120]}
            out["ended"] = ended
            out["at"] = state.get("at")
            out["dropped"] = int(state.get("dropped") or 0)
            out["overflow"] = int(state.get("overflow") or 0)
            out["known"] = True
    except Exception:            # noqa: BLE001 - health never raises
        out = {"known": False, "running": {}, "ended": {}, "stuck": {},
               "at": None}
    try:
        out["stuck"] = {k: v for k, v in
                        _kv_prefix(data_dir, "loop_stuck:").items() if v}
    except Exception:            # noqa: BLE001
        out["stuck"] = {}
    return out


def _ended_words(end: dict) -> str:
    how = end.get("how") or ""
    if how == "returned":
        return "it returned, so it is not running any more"
    if how == "died":
        return "it died: " + (end.get("err") or "no error recorded")
    if how == "cancelled":
        return "it was cancelled"
    if how == "unreadable":
        return "its end could not be read (" + (end.get("err") or "?") + ")"
    return "it ended"


def _loop_word(name: str, loops: dict) -> str:
    label = name.split(":", 1)[-1]
    # THE FLAG IS KEYED BY THE BARE NAME (gate 12-17): the stall watch writes
    # `loop_stuck:<name>` with the name it knows, and _kv_prefix strips the
    # prefix, so its keys are "schedule" while the registry's are
    # "loop:schedule". Comparing them raw meant STUCK never rendered: a stuck
    # loop read as running and the only sign was a raw flag value on a detail
    # line.
    if label in (loops.get("stuck") or {}):
        return label + " STUCK"
    if name in (loops.get("ended") or {}):
        return label + " STOPPED"
    return label + " running"


#: how stale the poll's last completed round trip may be before the channel
#: counts as deaf. The long-poll window is 50 s and the stall watch fires at
#: 150 s, so anything past that is already a stalled poller.
POLL_DEAF_S = 150.0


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
    store["orphan_last"] = _incident(cfg.data_dir)
    orphans = _orphans(cfg.data_dir)
    store["orphans"] = orphans
    pulse = _pulse(cfg.data_dir, pid_now)
    chan = _channel(cfg, tg)
    wa = _whatsapp(cfg, cfg.data_dir)
    loops = _loops(cfg, cfg.data_dir)
    problems = []
    if not up:
        problems.append(f"process is not running (data-dir lock {lock}"
                        + (f", pid {pid_now} is gone" if pid_now else "") + ")")
    if not store["ok"]:
        problems.append(f"store will not open: {store['error']}")
    elif store.get("writable") is False:
        # the failure that hides every other failure: the bot looks fine and is
        # not writing anything (live 12-17)
        problems.append(store.get("error") or "the store will not accept a "
                        "write, so nothing is being saved")
    if up and pulse["pulse_predates_process"]:
        problems.append(
            "the agent has been up "
            f"{pulse['process_age_s']:.0f}s and has not written a pulse yet, "
            "so it is either still booting or its store is not taking writes")
    if up and pulse["orphaned"]:
        # THE TWO FACTS THAT CANNOT BOTH BE TRUE (main 12-17): the store file
        # is being written and the agent's pulse is not in it. Say that,
        # instead of "the loops have stopped", which is what this box said for
        # four minutes while the agent was committing into an unlinked -wal.
        problems.append(
            "the agent is writing to a database file this process cannot "
            "see: its descriptor points at "
            + ", ".join(pulse["targets"]) + " and not at the file on disk, so "
            "anything it saves now is invisible here and will be lost when it "
            "restarts. Restart it. Its -wal and -shm were removed by name "
            "while it was running, and "
            + _who_removed(pulse.get("holders") or {}, pid_now))
    if str(store.get("dir_lock") or "").startswith("unlocked"):
        # A STORE THAT CANNOT LOCK MUST STILL RUN, AND MUST STILL SAY SO
        # (main 12-19): this is the filesystem, not a second process, and the
        # danger is that nobody ever learns the one-writer rule is not being
        # enforced here.
        problems.append(
            "the store is running without its directory lock ("
            + str(store.get("dir_lock")).split(" ", 1)[-1]
            + "), so a second process could open the same database and replace "
            "its write-ahead log. The data is fine; the one-writer rule is not "
            "being enforced on this filesystem.")
    if orphans["unrecorded"]:
        # AN ORPHAN THAT WAS KEPT AND NEVER ANNOUNCED (12-19): the file is the
        # recoverable half, the silence is not. Said here because health is
        # the one thing that reads the data dir whether or not the store is up.
        first = orphans["unrecorded"][0]
        problems.append(
            "an orphan WAL was kept and never announced: "
            f"{first['file']} ({first['bytes']} bytes) at {first['at']}"
            + (f" by pid {first['pid']}" if first["pid"] else "")
            + ". The store copies those bytes before it reconnects, so the "
            "detection happened and the process did not live to record it. "
            f"{orphans['count']} kept in all, {orphans['bytes']} bytes: they "
            "are readable and they are not in the database.")
    if not with_key:
        problems.append("no provider has its key in the environment")
    if not chan["ok"]:
        problems.append(f"no channel can reach it: {chan['detail']}")
    # A DEAF CHANNEL WITH A LIVE PROCESS IS UNHEALTHY (12-18). The box said
    # "active" for eleven minutes while the poller had not completed a round
    # trip for 198 seconds, because this line reads the pulse and the pulse was
    # fine. A poll age past the stall limit, or a poller that gave up, is a
    # problem however healthy the loop looks - "the service is up" and "nothing
    # can reach it" printed the same thing, which is the worst answer there is.
    if tg["enabled"] and up:
        _gave_up = _kv_str(cfg.data_dir, "poll_stopped")
        _age = tg.get("last_poll_age_s")
        if _gave_up:
            problems.append(
                "the telegram poller gave up and nothing is reading his "
                f"messages: {_gave_up}")
        elif _age is not None and _age > POLL_DEAF_S:
            problems.append(
                f"the telegram poller has not completed a round trip for "
                f"{int(_age)}s, so nothing from Telegram is reaching the "
                "agent even though the process is up")
    if tg["enabled"] and tg["api"] == "error":
        problems.append(f"telegram getMe failed: {tg.get('error', '')}")
    if tg["enabled"] and not tg["allowlist"] \
            and tg["unknown_senders"] == "silent":
        problems.append("telegram allowlist is empty and unknown senders are "
                        "ignored, so nobody can reach the bot")
    # A LOOP THAT ENDED IS THE FACT THE AGES ONLY HINT AT (main 12-17): the
    # deaf box had a live event loop, a frozen pulse and a climbing poll age,
    # and nothing said which loop had stopped. Only a stopped loop while the
    # process is up is a problem; before the first boot there is no registry
    # and that is not a failure.
    if up and loops.get("overflow"):
        problems.append(
            "the loop registry was too big to write "
            f"({loops['overflow']} bytes), so health cannot say which loops "
            "are running")
    if up and loops["known"]:
        for name, end in sorted(loops["ended"].items()):
            label = name.split(":", 1)[-1]
            problems.append(
                f"the {label} loop stopped at {end['at_str']} and has not "
                f"started again: " + _ended_words(end))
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
            "whatsapp": wa,
            "loops": loops,
            "pulse": pulse}


def _loop_lines(loops: dict) -> list:
    """The loops, by name, with the state each one is actually in.

    One line names every loop and its state; a stopped or stuck loop then
    gets its own line with the time it stopped and what happened, because
    that is the sentence the person reading a broken box needs."""
    if not loops:
        return []
    if loops.get("overflow"):
        return ["loops:     the loop registry was too big to write "
                f"({loops['overflow']} bytes), so no loop state is recorded"]
    if not loops.get("known"):
        return ["loops:     no loop registry yet (this process has not "
                "started its loops)"]
    names = sorted(set(loops.get("running") or {})
                   | set(loops.get("ended") or {}))
    if not names:
        # a registry that is known and empty is a fact, not a blank line
        return ["loops:     no loops are running (the registry holds none)"]
    out = ["loops:     " + ", ".join(_loop_word(n, loops) for n in names)
           + (f" ({loops['dropped']} older ends dropped)"
              if loops.get("dropped") else "")]
    for name, end in sorted((loops.get("ended") or {}).items()):
        label = name.split(":", 1)[-1]
        ago = (f", {_ago(end['age_s'])}" if end.get("age_s") is not None
               else "")
        out.append(f"loop:      {label} stopped at {end['at_str']}{ago} "
                   f"({_ended_words(end)})")
    for name, why in sorted((loops.get("stuck") or {}).items()):
        label = name.split(":", 1)[-1]
        out.append(f"loop:      {label} stuck: {str(why)[:80]}")
    return out


def _ago(seconds: float) -> str:
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return "just now"
    if seconds < 90:
        return f"{int(seconds)}s ago"
    if seconds < 5400:
        return f"{int(seconds // 60)}m ago"
    return f"{int(seconds // 3600)}h ago"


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
             ] + _loop_lines(h.get("loops") or {}) + [
             f"channel:   {'reachable (' + h['channel']['detail'] + ')' if h['channel']['ok'] else 'none: ' + h['channel']['detail']}",
             f"providers: {prov['with_key']}/{prov['count']} with a key"
             + (f" ({names})" if names else "")
             + (f", no declared window for "
                + ", ".join(i["name"] for i in prov["items"]
                            if not i.get("window")) if any(
                    not i.get("window") for i in prov["items"]) else ""),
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
        # A LINE MUST NOT CONTRADICT THE LINE ABOVE IT (row 138, 12-18): with
        # no named problem this defaulted to "no channel can reach it", so the
        # closing block said the channel was unreachable two lines under
        # "channel: reachable (telegram getMe answered)". It only says that
        # when the channel read says it; with nothing named and a reachable
        # channel it says that the verdict is the check's own and not a
        # measurement.
        if h["problems"]:
            why = h["problems"][0]
        elif not h["channel"]["ok"]:
            why = "no channel can reach it: " + h["channel"]["detail"]
        else:
            why = ("no problem was named, so this is the check's own verdict "
                   "rather than a measurement")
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
