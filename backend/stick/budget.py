"""Resource budget: the box is cheap and stays cheap.

An idle agent that slowly grows is how a 2 GB box falls over in three weeks.
Every store that grows has one stated rule here, and every rule rolls up
before it removes anything: what a rule took out is recorded in kv
(`budget:rolled:<store>`) so a number is never lost without a trace.

    python -m stick --budget /etc/solus/config.yaml     one line per store

Nothing here runs on the turn path. `enforce()` is called on a timer
(cfg.budget_minutes, default 360) and is bounded work: it counts rows, and
only when a store is over its bound does it delete in chunks.
"""
from __future__ import annotations

import json
import os
import shutil
import time

KV_ROLLED = "budget:rolled:"
DAY = 86400.0

# store, bound, rule. The order is the order they are checked in.
RULES = [
    # (name, human rule)
    ("messages", "30 days, and never more than 5000 rows; what goes is "
                 "counted per day first"),
    ("audit", "90 days, and never more than 20000 rows; counts per action "
              "per day are kept"),
    ("usage", "400 days of per-day rows; older months are summed into one "
              "kv row each"),
    ("schedule_runs", "30 days, and never more than 5000 rows; counts by "
                      "status per day are kept"),
    ("app_outbox", "the last 500 events: it is a replay buffer, not a log"),
    ("memory", "2000 facts and 4 MB of text; the oldest are compacted into "
               "a monthly digest row, not dropped"),
    ("out", "files older than 14 days, and 200 MB in total"),
    ("inbox", "files he sent older than 30 days, and 500 MB in total"),
    ("split", "parts of a split delivery older than 7 days, and 200 MB"),
    ("log", "4 MB per file, 3 files kept (the deployed box also has the "
            "logrotate rule)"),
]

MAX_MESSAGES = 5000
MAX_MESSAGE_DAYS = 30
MAX_AUDIT = 20000
MAX_AUDIT_DAYS = 90
MAX_USAGE_DAYS = 400
MAX_RUNS = 5000
MAX_RUN_DAYS = 30
MAX_OUTBOX = 500
MAX_MEMORY_ROWS = 2000
MAX_MEMORY_BYTES = 4 * 1024 * 1024
OUT_MAX_MB = 200
OUT_MAX_AGE_D = 14
INBOX_MAX_MB = 500
INBOX_MAX_AGE_D = 30
SPLIT_MAX_MB = 200
SPLIT_MAX_AGE_D = 7
LOG_MAX_BYTES = 4 * 1024 * 1024
LOG_KEEP = 3


def _now(now=None) -> float:
    return time.time() if now is None else now


TABLES = {"messages": "messages", "audit": "audit", "usage": "usage",
          "schedule_runs": "schedule_runs", "app_outbox": "app_outbox",
          "memory": "memory"}


def has_table(store, name: str) -> bool:
    """A store whose table this build never created is not a store to bound
    (app_outbox only exists once the app api has started)."""
    table = TABLES.get(name)
    if not table:
        return True
    try:
        row = store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        return bool(row)
    except Exception:       # noqa: BLE001
        return False


def _count(store, sql: str, args=()) -> int:
    try:
        row = store.db.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:       # noqa: BLE001
        return 0


def _rolled(store, name: str, add: dict) -> None:
    """Record what a rule took out, so the number survives the rows."""
    if not add:
        return
    key = KV_ROLLED + name
    try:
        cur = json.loads(store.kv_get(key, "") or "{}")
    except (ValueError, TypeError):
        cur = {}
    for k, v in add.items():
        cur[k] = cur.get(k, 0) + v
    # keep the record itself bounded: the newest 60 day-keys only
    if len(cur) > 60:
        for k in sorted(cur)[:-60]:
            cur.pop(k, None)
    store.kv_set(key, json.dumps(cur))


def _du(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                continue
    return total


# ------------------------------------------------------------------ measure
def _proc_self() -> dict:
    """CPU seconds, RSS and open fds of this process, from /proc."""
    out = {"cpu_s": None, "rss_mb": None, "fds": None}
    try:
        with open("/proc/self/stat") as f:
            parts = f.read().split()
        ticks = int(parts[13]) + int(parts[14])
        out["cpu_s"] = round(ticks / os.sysconf("SC_CLK_TCK"), 2)
    except (OSError, ValueError, IndexError):
        pass
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    out["rss_mb"] = round(int(line.split()[1]) / 1024, 1)
                    break
    except (OSError, ValueError):
        pass
    try:
        out["fds"] = len(os.listdir("/proc/self/fd"))
    except OSError:
        pass
    return out


def measure(store, data_dir: str) -> dict:
    """The live numbers, not an estimate. CPU and RSS are of this process."""
    m = _proc_self()
    db = os.path.join(data_dir, "solus.db")
    m.update({
        "db_mb": round(_size(db) / (1024 * 1024), 2),
        "data_mb": round(_du(data_dir) / (1024 * 1024), 2),
        "disk_free_mb": None,
        "rows": {name: _rows(store, name) for name, _ in RULES
                 if name not in ("out", "log")},
    })
    try:
        m["disk_free_mb"] = round(shutil.disk_usage(data_dir).free
                                  / (1024 * 1024))
    except OSError:
        pass
    return m


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _rows(store, name: str) -> int:
    table = TABLES.get(name)
    if not table:
        return 0
    return _count(store, f"SELECT count(*) FROM {table}")


def report(store, data_dir: str) -> list[str]:
    """One short line per store: what it holds now and the rule it obeys."""
    now = _now()
    m = measure(store, data_dir)
    lines = []
    for name, rule in RULES:
        if name in ("out", "log"):
            continue
        n = m["rows"].get(name, 0)
        extra = ""
        if name == "messages":
            oldest = _oldest_age(store, "messages", now)
            extra = f", oldest {oldest}" if oldest else ""
        lines.append(f"{name}: {n} rows{extra} (rule: {rule})")
    out_dir = os.path.join(data_dir, "out")
    lines.append(f"out: {len(os.listdir(out_dir)) if os.path.isdir(out_dir) else 0}"
                 f" files, {_du(out_dir) // (1024 * 1024)} MB (rule: "
                 f"{dict(RULES)['out']})")
    log = os.path.join(data_dir, "log.jsonl")
    lines.append(f"log: {_size(log) // 1024} KB (rule: {dict(RULES)['log']})")
    lines.append(f"process: {m['cpu_s']}s cpu, {m['rss_mb']} MB rss, "
                 f"{m['fds']} fds, data {m['data_mb']} MB, "
                 f"{m['disk_free_mb']} MB free on disk")
    return lines


def _oldest_age(store, table: str, now: float) -> str:
    try:
        row = store.db.execute(f"SELECT min(ts) FROM {table}").fetchone()
        if not row or not row[0]:
            return ""
        d = max(0, int((now - float(row[0])) / DAY))
        return f"{d}d"
    except Exception:       # noqa: BLE001
        return ""


# ------------------------------------------------------------------ enforce
def enforce(store, data_dir: str, now: float | None = None,
            dry: bool = False) -> list[dict]:
    """Bring every store back under its rule. Returns what each rule did."""
    now = _now(now)
    done = []
    for name, fn in (("messages", _messages), ("audit", _audit),
                     ("usage", _usage), ("schedule_runs", _runs),
                     ("app_outbox", _outbox), ("memory", _memory),
                     ("out", _out), ("inbox", _inbox), ("split", _split),
                     ("log", _log)):
        if not has_table(store, name):
            continue
        try:
            before = _measure_one(store, data_dir, name)
            res = fn(store, data_dir, now, dry)
            after = _measure_one(store, data_dir, name)
        except Exception as e:      # noqa: BLE001
            done.append({"store": name, "error": f"{type(e).__name__}: {e}"})
            continue
        if res:
            done.append({"store": name, "before": before, "after": after,
                         "rolled": res})
    return done


def _vacuum(store, deleted: int) -> None:
    """Deleted rows leave free pages behind, so a pruned database file stays
    as big as its worst day. VACUUM only when a real number of rows went and
    the freelist is worth reclaiming: it rewrites the file, so it is not
    something to run on every pass."""
    if deleted < 500:
        return
    try:
        free = store.db.execute("PRAGMA freelist_count").fetchone()[0]
        pages = store.db.execute("PRAGMA page_count").fetchone()[0]
        if pages and free / pages < 0.10:
            return
        store.db.execute("VACUUM")
    except Exception:       # noqa: BLE001
        pass


def _measure_one(store, data_dir: str, name: str):
    if name == "out":
        d = os.path.join(data_dir, "out")
        return f"{len(os.listdir(d)) if os.path.isdir(d) else 0} files"
    if name == "inbox":
        d = os.path.join(data_dir, "inbox")
        return f"{len(os.listdir(d)) if os.path.isdir(d) else 0} files"
    if name == "split":
        d = os.path.join(data_dir, "out", "split")
        return f"{len(os.listdir(d)) if os.path.isdir(d) else 0} parts"
    if name == "log":
        return f"{_size(os.path.join(data_dir, 'log.jsonl')) // 1024} KB"
    return _rows(store, name)


def _messages(store, data_dir, now, dry) -> dict:
    """30 days and 5000 rows. What goes is counted per day first, so the
    rollup still knows how much conversation happened."""
    cutoff = now - (MAX_MESSAGE_DAYS - 1) * DAY   # "30 days" means 30
    old = store.db.execute(
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch') AS d, count(*) "
        "FROM messages WHERE ts < ? GROUP BY d", (cutoff,)).fetchall()
    kept = _count(store, "SELECT count(*) FROM messages WHERE ts >= ?",
                  (cutoff,))
    extra = max(0, kept - MAX_MESSAGES)      # measured after the age cut
    if not old and not extra:
        return {}
    rolled = {f"messages:{r[0]}": int(r[1]) for r in old}
    if extra:
        rolled["messages:over_cap"] = extra
    if dry:
        return rolled
    _rolled(store, "messages", rolled)
    store.db.execute("DELETE FROM messages WHERE ts < ?", (cutoff,))
    if extra:
        # the oldest rows over the cap, never the newest ones
        store.db.execute(
            "DELETE FROM messages WHERE id IN (SELECT id FROM messages "
            "ORDER BY ts ASC LIMIT ?)", (extra,))
    store.db.commit()
    _vacuum(store, len(old) + extra)
    return rolled


def _audit(store, data_dir, now, dry) -> dict:
    cutoff = now - (MAX_AUDIT_DAYS - 1) * DAY
    rows = store.db.execute(
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch') AS d, action, "
        "count(*) FROM audit WHERE ts < ? GROUP BY d, action",
        (cutoff,)).fetchall()
    kept = _count(store, "SELECT count(*) FROM audit WHERE ts >= ?",
                  (cutoff,))
    extra = max(0, kept - MAX_AUDIT)
    if not rows and not extra:
        return {}
    rolled: dict = {}
    for d, action, n in rows:
        rolled[f"audit:{d}:{action}"] = int(n)
    if extra:
        rolled["audit:over_cap"] = extra
    if dry:
        return rolled
    _rolled(store, "audit", rolled)
    store.db.execute("DELETE FROM audit WHERE ts < ?", (cutoff,))
    if extra:
        store.db.execute("DELETE FROM audit WHERE id IN (SELECT id FROM "
                         "audit ORDER BY ts ASC LIMIT ?)", (extra,))
    store.db.commit()
    _vacuum(store, len(rows) + extra)
    return rolled


def _usage(store, data_dir, now, dry) -> dict:
    """Per-day usage rows are tiny; a year of them is the bound. Older
    months are summed into one kv row each before they go."""
    keep = time.strftime("%Y-%m-%d",
                         time.gmtime(now - (MAX_USAGE_DAYS - 1) * DAY))
    rows = store.db.execute(
        "SELECT substr(day,1,7) AS m, sum(calls), sum(prompt), "
        "sum(completion), sum(cost) FROM usage WHERE day < ? "
        "GROUP BY m", (keep,)).fetchall()
    if not rows:
        return {}
    rolled = {}
    for m, calls, prompt, completion, cost in rows:
        rolled[f"usage:{m}"] = {"calls": int(calls or 0),
                                "prompt": int(prompt or 0),
                                "completion": int(completion or 0),
                                "cost": round(float(cost or 0), 4)}
    if dry:
        return rolled
    key = KV_ROLLED + "usage"
    cur = {}
    try:
        cur = json.loads(store.kv_get(key, "") or "{}")
    except (ValueError, TypeError):
        cur = {}
    cur.update(rolled)
    store.kv_set(key, json.dumps(cur))
    store.db.execute("DELETE FROM usage WHERE day < ?", (keep,))
    store.db.commit()
    _vacuum(store, len(rows))
    return rolled


def _runs(store, data_dir, now, dry) -> dict:
    cutoff = now - (MAX_RUN_DAYS - 1) * DAY
    rows = store.db.execute(
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch') AS d, status, "
        "count(*) FROM schedule_runs WHERE ts < ? GROUP BY d, status",
        (cutoff,)).fetchall()
    kept = _count(store, "SELECT count(*) FROM schedule_runs WHERE ts >= ?",
                  (cutoff,))
    extra = max(0, kept - MAX_RUNS)
    if not rows and not extra:
        return {}
    rolled = {f"runs:{d}:{st}": int(n) for d, st, n in rows}
    if extra:
        rolled["runs:over_cap"] = extra
    if dry:
        return rolled
    _rolled(store, "schedule_runs", rolled)
    store.db.execute("DELETE FROM schedule_runs WHERE ts < ?", (cutoff,))
    if extra:
        store.db.execute("DELETE FROM schedule_runs WHERE id IN (SELECT id "
                         "FROM schedule_runs ORDER BY ts ASC LIMIT ?)",
                         (extra,))
    store.db.commit()
    _vacuum(store, len(rows) + extra)
    return rolled


def _outbox(store, data_dir, now, dry) -> dict:
    total = _count(store, "SELECT count(*) FROM app_outbox")
    extra = max(0, total - MAX_OUTBOX)
    if not extra:
        return {}
    if dry:
        return {"outbox:over_cap": extra}
    store.db.execute("DELETE FROM app_outbox WHERE seq IN (SELECT seq FROM "
                     "app_outbox ORDER BY seq ASC LIMIT ?)", (extra,))
    store.db.commit()
    _vacuum(store, extra)
    return {"outbox:over_cap": extra}


def _memory(store, data_dir, now, dry) -> dict:
    """Facts are the agent's own memory, so nothing is dropped: the oldest
    are compacted into a monthly digest row in kv, with their ids and the
    first line of each."""
    # PINNED ROWS ARE NOT COMPACTED (main 12-17): "keep this forever" means
    # the row is never rolled into the monthly digest and never deleted to
    # make room. They are excluded from the cap and from the sweep, so the
    # oldest unpinned rows go first and the kept ones stay live however much
    # he keeps.
    total = _count(store, "SELECT count(*) FROM memory WHERE pinned=0")
    bytes_ = _count(store,
                    "SELECT coalesce(sum(length(text)),0) FROM memory "
                    "WHERE pinned=0")
    if total <= MAX_MEMORY_ROWS and bytes_ <= MAX_MEMORY_BYTES:
        return {}
    over = max(0, total - MAX_MEMORY_ROWS)
    rows = store.db.execute(
        "SELECT id, substr(text, 1, 120) FROM memory WHERE pinned=0 "
        "ORDER BY id ASC LIMIT ?", (max(over, total // 4),)).fetchall()
    if not rows:
        return {}
    digest: dict = {}
    for rid, text in rows:
        month = time.strftime("%Y-%m", time.gmtime(now))
        digest.setdefault(f"memory:{month}", []).append(
            {"id": int(rid), "text": (text or "").strip()})
    if dry:
        return {k: len(v) for k, v in digest.items()}
    key = KV_ROLLED + "memory"
    cur = {}
    try:
        cur = json.loads(store.kv_get(key, "") or "{}")
    except (ValueError, TypeError):
        cur = {}
    for k, items in digest.items():
        cur.setdefault(k, []).extend(items)
    store.kv_set(key, json.dumps(cur))
    ids = [int(r[0]) for r in rows]
    store.db.execute(
        "DELETE FROM memory WHERE id IN (%s)" % ",".join("?" * len(ids)),
        ids)
    store.db.commit()
    return {k: len(v) for k, v in digest.items()}


def _out(store, data_dir, now, dry) -> dict:
    """Job output files: older than two weeks, and 200 MB in total."""
    d = os.path.join(data_dir, "out")
    if not os.path.isdir(d):
        return {}
    cutoff = now - OUT_MAX_AGE_D * DAY
    gone, freed = 0, 0
    files = []
    for name in os.listdir(d):
        p = os.path.join(d, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, p))
    for mtime, size, p in files:
        if mtime < cutoff and not dry:
            try:
                os.remove(p)
                gone += 1
                freed += size
            except OSError:
                pass
        elif mtime < cutoff:
            gone += 1
            freed += size
    total = sum(s for _m, s, _p in files)
    if total > OUT_MAX_MB * 1024 * 1024:
        for mtime, size, p in sorted(files):
            if total <= OUT_MAX_MB * 1024 * 1024:
                break
            if dry:
                gone += 1
                freed += size
                total -= size
                continue
            try:
                os.remove(p)
                gone += 1
                freed += size
                total -= size
            except OSError:
                pass
    if not gone:
        return {}
    rolled = {"files": gone, "bytes": freed}
    if not dry:
        _rolled(store, "out", rolled)
    return rolled


def _note_cleaned(store, names: list, now: float) -> None:
    """Record what a sweep removed, by name, so a later question about a file
    gets "it was cleaned up on <date>" instead of "I don't have it".

    A file he sent and was told is in his inbox, or a part of a delivery, is
    a thing he may come back to. Removing it is allowed; removing it and
    leaving the sentence he was given standing as though nothing happened is
    not (12-16)."""
    if not names:
        return
    try:
        raw = store.kv_get("files_cleaned", "[]")
        try:
            kept = json.loads(raw)
        except ValueError:
            kept = []
        if not isinstance(kept, list):
            kept = []
        stamp = int(now)
        kept.extend({"name": n, "at": stamp} for n in names)
        store.kv_set("files_cleaned", json.dumps(kept[-500:]))
    except Exception:      # noqa: BLE001 - a bookkeeping row never blocks
        pass


def cleaned_lookup(store, name: str):
    """When a sweep removed a file with this name, or None.

    A file that is gone and was never swept is a different thing from a file
    that was cleaned up on a date: the first is a problem, the second is a
    rule doing its job, and he is owed the difference."""
    try:
        kept = json.loads(store.kv_get("files_cleaned", "[]"))
    except ValueError:
        return None
    for row in reversed(kept if isinstance(kept, list) else []):
        if isinstance(row, dict) and row.get("name") == name:
            return float(row.get("at") or 0)
    return None


def _sweep_dir(store, d: str, now: float, dry: bool, max_age_d: int,
               max_mb: int, only=None) -> dict:
    """The shared shape of a file sweep: age first, then total size, oldest
    first, and every removed name written down."""
    if not os.path.isdir(d):
        return {}
    cutoff = now - max_age_d * DAY
    files, gone, freed, names = [], 0, 0, []
    for name in os.listdir(d):
        p = os.path.join(d, name)
        try:
            if only and not only(name):
                continue
            st = os.stat(p)
        except OSError:
            continue
        if not os.path.isfile(p):
            continue
        files.append((st.st_mtime, st.st_size, p, name))
    for mtime, size, p, name in list(files):
        if mtime >= cutoff:
            continue
        if not dry:
            try:
                os.remove(p)
                names.append(name)
            except OSError:
                continue
        files.remove((mtime, size, p, name))
        gone += 1
        freed += size
    total = sum(s for _m, s, _p, _n in files)
    for mtime, size, p, name in sorted(files):
        if total <= max_mb * 1024 * 1024:
            break
        if not dry:
            try:
                os.remove(p)
                names.append(name)
            except OSError:
                continue
        total -= size
        gone += 1
        freed += size
    if not gone:
        return {}
    rolled = {"files": gone, "bytes": freed}
    if not dry:
        _note_cleaned(store, names, now)
        _rolled(store, "inbox" if os.path.basename(d) == "inbox" else "split",
                rolled)
    return rolled


def _inbox(store, data_dir, now, dry) -> dict:
    """The files he sent. Bounded, because on a five gigabyte box an inbox
    that only grows is the disk; and every removal is recorded, so the line
    that told him where his file was can be answered honestly later."""
    return _sweep_dir(store, os.path.join(data_dir, "inbox"), now, dry,
                      INBOX_MAX_AGE_D, INBOX_MAX_MB)


def _split(store, data_dir, now, dry) -> dict:
    """Parts of a split delivery. They are derived from a file that still
    exists, so they go sooner than anything else."""
    return _sweep_dir(store, os.path.join(data_dir, "out", "split"), now, dry,
                      SPLIT_MAX_AGE_D, SPLIT_MAX_MB,
                      only=lambda n: ".part" in n)


def _rotate(data_dir: str, name: str) -> dict:
    """One file: rotate at LOG_MAX_BYTES, keep LOG_KEEP. Nothing else."""
    path = os.path.join(data_dir, name)
    size = _size(path)
    if size <= LOG_MAX_BYTES:
        return {}
    for i in range(LOG_KEEP - 1, 0, -1):
        src = f"{path}.{i}"
        dst = f"{path}.{i + 1}"
        if os.path.exists(src):
            os.replace(src, dst)
    try:
        os.replace(path, path + ".1")
    except OSError:
        return {}
    open(path, "w").close()
    return {"rotated_bytes": size}


def _log(store, data_dir, now, dry) -> dict:
    """log.jsonl and crash.log: rotate at 4 MB each, keep three each. Same
    rule as the logrotate file the installer writes, for a host that has no
    logrotate.

    crash.log IS IN THIS SWEEP (main 12-21, #538): a crash dump is written
    once per process start and only when something dies, and a file nothing
    bounds is the first crash after a year of noise being unreadable. It is
    the same routine as log.jsonl rather than a second rule that drifts.
    """
    names = ("log.jsonl", "crash.log")
    if dry:
        size = sum(_size(os.path.join(data_dir, n)) for n in names
                   if _size(os.path.join(data_dir, n)) > LOG_MAX_BYTES)
        return {"rotated_bytes": size} if size else {}
    rolled = {}
    for name in names:
        got = _rotate(data_dir, name)
        if got:
            rolled[name] = got["rotated_bytes"]
    if not rolled:
        return {}
    total = sum(rolled.values())
    # the roll names which file rolled, under its own key: _rolled() adds
    # numbers into one record, so the names cannot go in beside the total
    _rolled(store, "log", {"rotated_bytes": total})
    _rolled(store, "log_files", dict(rolled))
    return {"rotated_bytes": total, "files": rolled}


def main(cfg_path: str, as_json: bool = False, now: float | None = None) -> int:
    from . import config as config_mod
    from .store import Store
    try:
        cfg = config_mod.load(cfg_path)
    except Exception as e:      # noqa: BLE001
        print(f"budget: config: {type(e).__name__}: {str(e)[:160]}")
        return 1
    try:
        # READ-ONLY (12-18, recut 12-19): the budget only measures and
        # reports. Opening the store for writing here took the live agent's
        # WAL.
        store = Store(cfg.data_dir, read_only=True)
    except Exception as e:      # noqa: BLE001
        from .migrations import TooNew
        if isinstance(e, TooNew):
            print(str(e))
            return 1
        raise
    try:
        if as_json:
            print(json.dumps({"measure": measure(store, cfg.data_dir),
                              "report": report(store, cfg.data_dir),
                              "rules": dict(RULES)}, indent=2))
            return 0
        for line in report(store, cfg.data_dir):
            print(line)
        return 0
    finally:
        store.close()
