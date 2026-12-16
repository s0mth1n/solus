"""Are the backups any good?

The weekly job takes a snapshot and checks its own integrity, four are kept,
and store._restore_backup can put one back. What nothing did was *restore*
one: a backup that has never been opened is a hope, not a backup. This opens
the newest snapshot in a temp directory with a real sqlite connection, reads
what is in it, and says so in one line.

    python -m solus --backup-check <config>    one line, exit 1 if it is bad

Nothing here touches the live data directory: the snapshot is copied to a
temp dir, opened read-only there, and the temp dir is removed.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time

DAY = 86400.0
STALE_DAYS = 8          # the job is weekly; a week plus a day is late
KV_SAID = "backup_check_said"   # the day a boot line was last sent


def snapshots(data_dir: str) -> list[str]:
    """The snapshots on disk, newest first."""
    d = os.path.join(data_dir, "backups")
    try:
        names = [f for f in os.listdir(d)
                 if f.startswith("solus-") and f.endswith(".db")]
    except OSError:
        return []
    return [os.path.join(d, n) for n in sorted(names, reverse=True)]


def newest(data_dir: str) -> str:
    got = snapshots(data_dir)
    return got[0] if got else ""


def _counts(db_path: str) -> dict:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    try:
        out = {"schema": int(con.execute("PRAGMA user_version").fetchone()[0]),
               "tables": 0, "messages": 0, "memory": 0}
        out["tables"] = int(con.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0])
        for table, key in (("messages", "messages"), ("memory", "memory")):
            try:
                out[key] = int(con.execute(
                    f"SELECT count(*) FROM {table}").fetchone()[0])
            except sqlite3.Error:
                out[key] = 0
        return out
    finally:
        con.close()


def verify(data_dir: str, snapshot: str = "") -> dict:
    """Restore the newest snapshot (or the one named) into a temp dir and open
    it. Returns {ok, snapshot, age_days, size_mb, rows, memory_files, error}."""
    snap = snapshot or newest(data_dir)
    out = {"ok": False, "snapshot": os.path.basename(snap) if snap else "",
           "age_days": None, "size_mb": None, "rows": {}, "memory_files": 0,
           "error": "", "count": len(snapshots(data_dir))}
    if not snap or not os.path.exists(snap):
        out["error"] = ("no backup has been taken yet" if not snap
                        else f"the newest snapshot {snap} is gone")
        return out
    try:
        st = os.stat(snap)
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out["age_days"] = round((time.time() - st.st_mtime) / DAY, 1)
    out["size_mb"] = round(st.st_size / (1024 * 1024), 2)
    tmp = tempfile.mkdtemp(prefix="solus-backup-check-")
    try:
        copy = os.path.join(tmp, "restored.db")
        try:
            shutil.copy2(snap, copy)
        except OSError as e:
            out["error"] = f"the snapshot could not be copied: {e}"
            return out
        try:
            con = sqlite3.connect(f"file:{copy}?mode=ro", uri=True,
                                  timeout=5.0)
            try:
                check = con.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error as e:
            out["error"] = f"it will not open: {type(e).__name__}: {e}"
            return out
        if check != "ok":
            out["error"] = f"its own integrity check says {check!r}"
            return out
        try:
            out["rows"] = _counts(copy)
        except sqlite3.Error as e:
            out["error"] = f"it opens but will not read: {type(e).__name__}: {e}"
            return out
        # the memory files that belong to this snapshot
        stem = os.path.basename(snap)[len("solus-"):-len(".db")]
        bdir = os.path.dirname(snap)
        try:
            out["memory_files"] = sum(
                1 for f in os.listdir(bdir) if f.startswith(stem + "-"))
        except OSError:
            out["memory_files"] = 0
        out["ok"] = True
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def line(r: dict, stale_days: int = STALE_DAYS) -> str:
    """One line: what the newest backup is, and whether it restores."""
    if not r.get("snapshot"):
        return ("backup: none has been taken yet - the weekly job makes the "
                "first one, or run `solus-ctl backups` after it has.")
    head = (f"backup: newest {r['snapshot']}, {r['age_days']} days old, "
            f"{r['size_mb']} MB")
    if r["ok"]:
        rows = r["rows"]
        return (f"{head}, restores cleanly (schema {rows.get('schema')}, "
                f"{rows.get('messages', 0)} messages, "
                f"{rows.get('memory', 0)} facts, "
                f"{r['memory_files']} memory files); {r['count']} kept.")
    why = r.get("error") or "it did not verify"
    return f"{head}, but it does not restore: {why}. {r['count']} kept."


def late(r: dict, stale_days: int = STALE_DAYS) -> bool:
    """Is this backup worth telling him about: missing, broken, or late."""
    if not r.get("ok"):
        return True
    return (r.get("age_days") or 0) > stale_days


def boot_line(store, data_dir: str, stale_days: int = STALE_DAYS) -> str:
    """At boot: if the newest backup is missing, broken or late, say so once
    a day rather than on every restart."""
    r = verify(data_dir)
    if not late(r, stale_days):
        return ""
    today = time.strftime("%Y-%m-%d")
    try:
        said = store.kv_get(KV_SAID, "")
        if said == today:
            return ""
        store.kv_set(KV_SAID, today)
    except Exception:       # noqa: BLE001
        pass
    return line(r, stale_days)
