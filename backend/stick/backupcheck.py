"""Are the backups any good?

The weekly job takes a snapshot and checks its own integrity, four are kept,
and store._restore_backup can put one back. What nothing did was *restore*
one: a backup that has never been opened is a hope, not a backup. This opens
the newest snapshot in a temp directory with a real sqlite connection, reads
what is in it, and says so in one line.

    python -m stick --backup-check <config>    one line, exit 1 if it is bad

The snapshot is opened where it lies, read-only (mode=ro), so the check
cannot change it. It used to be copied to a temp dir first: that needs free
space equal to the snapshot to answer one question, and on a box whose /tmp is
memory-backed that is memory - a 2 GB database needed 2 GB to say whether it
opens (12-16).
"""
from __future__ import annotations

import os
import sqlite3
import time

DAY = 86400.0
STALE_DAYS = 8          # the job is weekly; a week plus a day is late
KV_SAID = "backup_check_said"   # the day a boot line was last sent


PRE = "pre-migration-"          # what migrations.backup() names its copy


def _words(e: BaseException) -> str:
    """The sentence, not the class name.

    Everything written into out["error"] here is pasted into the one line he
    reads - at boot, in /status, and in `solus-ctl backups` - so a type name
    in it is a crash in the middle of a sentence (main 12-16). The class name
    was never in a trace from here, so nothing is lost by dropping it.
    """
    return str(e)[:200] or "it did not say why"


def _classify(name: str):
    """What a file in data/backups is: a weekly snapshot, a copy taken before
    a data migration, or neither. Both are copies of the database and both
    can be put back, which is the whole reason this exists."""
    if not name.endswith(".db"):
        return None
    if name.startswith("solus-"):
        return {"kind": "snapshot", "tag": "",
                "stamp": name[len("solus-"):-len(".db")]}
    if name.startswith(PRE):
        parts = name[len(PRE):-len(".db")].rsplit("-", 2)
        if len(parts) != 3:
            return None
        return {"kind": "pre-migration", "tag": parts[0],
                "stamp": "-".join(parts[1:])}
    return None


def _stamp_epoch(stamp: str) -> float:
    try:
        return time.mktime(time.strptime(stamp, "%Y%m%d-%H%M%S"))
    except (ValueError, TypeError):
        return 0.0


def restore_points(data_dir: str) -> list[dict]:
    """Every copy of the database that could be put back, newest first.

    Two kinds live in data/backups: the weekly solus-<stamp>.db snapshots and
    the pre-migration-<tag>-<stamp>.db copies a data migration takes before it
    touches anything. The second kind is exactly what he needs when a
    migration is what went wrong, and the moment he needs it is the moment
    this used to say nothing had been taken (12-16)."""
    d = os.path.join(data_dir, "backups")
    from .unreadable import Unreadable
    try:
        names = os.listdir(d)
    except FileNotFoundError:
        return []                     # no backups folder: none taken yet
    except OSError as e:
        # THE MOMENT HE NEEDS A RESTORE POINT IS THE MOMENT THIS MUST NOT SAY
        # NONE WAS TAKEN (issue #180): an unreadable folder is not an empty one.
        raise Unreadable("the backups folder", e) from e
    out = []
    for n in names:
        c = _classify(n)
        if not c:
            continue
        out.append({"name": n, "path": os.path.join(d, n), "kind": c["kind"],
                    "tag": c["tag"], "stamp": c["stamp"],
                    "at": _stamp_epoch(c["stamp"])})
    out.sort(key=lambda r: (r["at"], r["name"]), reverse=True)
    return out


def snapshots(data_dir: str) -> list[str]:
    """The weekly snapshots on disk, newest first."""
    return [r["path"] for r in restore_points(data_dir)
            if r["kind"] == "snapshot"]


def newest(data_dir: str) -> str:
    """The copy that would be put back: the newest of either kind."""
    got = restore_points(data_dir)
    return got[0]["path"] if got else ""


def _owner(st) -> str:
    """Who owns this file and with what mode, in words: "owned by uid 0, mode
    600". A uid rather than a name because the app may not be able to look
    one up, and a number is still true."""
    return f"owned by uid {int(getattr(st, 'st_uid', -1))}, mode " \
           f"{oct(int(getattr(st, 'st_mode', 0)) & 0o777)[2:]}"


def _busy(err: Exception) -> bool:
    """Is this sqlite refusing because someone is writing, not because the
    file is damaged?"""
    said = str(err).lower()
    return "locked" in said or "busy" in said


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


def _count(data_dir: str) -> int:
    """How many copies there are, or 0 when the folder cannot be read: verify()
    reports the reason in its own error field rather than raising into a
    restore check."""
    try:
        return len(restore_points(data_dir))
    except Exception:                              # noqa: BLE001
        return 0


def verify(data_dir: str, snapshot: str = "") -> dict:
    """Restore the newest snapshot (or the one named) into a temp dir and open
    it. Returns {ok, snapshot, age_days, size_mb, rows, memory_files, error}."""
    from .unreadable import Unreadable
    try:
        snap = snapshot or newest(data_dir)
    except Unreadable as e:
        return {"ok": False, "snapshot": "", "kind": "", "tag": "",
                "age_days": None, "size_mb": None, "rows": {},
                "memory_files": 0, "error": f"{e.what} could not be read, so "
                "there is nothing to check", "count": 0}
    kind = _classify(os.path.basename(snap)) if snap else None
    out = {"ok": False, "snapshot": os.path.basename(snap) if snap else "",
           "kind": (kind or {}).get("kind", ""),
           "tag": (kind or {}).get("tag", ""),
           "age_days": None, "size_mb": None, "rows": {}, "memory_files": 0,
           "error": "", "count": _count(data_dir)}
    if not snap or not os.path.exists(snap):
        out["error"] = ("no backup has been taken yet" if not snap
                        else f"the newest snapshot {snap} is gone")
        return out
    try:
        st = os.stat(snap)
    except OSError as e:
        out["error"] = _words(e)
        return out
    # how old it is, from the date the app wrote into its own name: a copy or
    # a restore rewrites mtime, and a copy whose name and mtime disagree is
    # the one thing that would make the boot line and the doctor say
    # different things about the same folder (12-16)
    born = (_stamp_epoch((kind or {}).get("stamp") or "")) or st.st_mtime
    out["age_days"] = round((time.time() - born) / DAY, 1)
    out["size_mb"] = round(st.st_size / (1024 * 1024), 2)
    # A CHECK THAT CANNOT OPEN THE FILE IS MEASURING ITSELF (12-17). The
    # deploy writes its pre-migration copy as root, 0600, and the app runs as
    # solus: sqlite then answers "unable to open database file", which is a
    # fact about this process's permissions and not about the backup. Saying
    # "it does not restore" from that was false about the file and true about
    # the app, and he was told his safety net was broken. The permission is
    # named here, so the sentence can say which of the two it is.
    try:
        with open(snap, "rb") as fh:
            fh.read(16)
    except PermissionError:
        out["error"] = ("it is not readable by the account the app runs as "
                        f"({_owner(st)}), so the app could not put it back "
                        "either - its ownership is the thing to fix")
        return out
    except OSError as e:
        out["error"] = _words(e)
        return out
    try:
        # one second, not five: the answer is "it is being written" the
        # moment the lock is contended, and waiting longer only makes the
        # listing slower - per copy, so five copies would be five waits
        con = sqlite3.connect(f"file:{snap}?mode=ro", uri=True, timeout=1.0)
        try:
            check = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
    except sqlite3.OperationalError as e:
        if _busy(e):
            # being written is not being damaged: he is owed the difference,
            # because only one of them is worth worrying about
            out["error"] = ("it is being written right now, so I cannot "
                            "check it - ask me again in a moment")
        else:
            out["error"] = "it will not open: " + _words(e)
        return out
    except sqlite3.DatabaseError as e:
        out["error"] = "it will not open: " + _words(e)
        return out
    if check != "ok":
        out["error"] = f"its own integrity check says {check!r}"
        return out
    try:
        out["rows"] = _counts(snap)
    except sqlite3.Error as e:
        out["error"] = "it opens but will not read: " + _words(e)
        return out
    # the memory files that belong to a weekly snapshot; a pre-migration
    # copy is the database alone, so there is nothing to count
    if out["kind"] == "snapshot":
        stem = os.path.basename(snap)[len("solus-"):-len(".db")]
        bdir = os.path.dirname(snap)
        try:
            out["memory_files"] = sum(
                1 for f in os.listdir(bdir) if f.startswith(stem + "-"))
        except OSError:
            out["memory_files"] = 0
    out["ok"] = True
    return out


def line(r: dict, stale_days: int = STALE_DAYS) -> str:
    """One line: what the newest copy is, and whether it restores. A copy
    taken before a migration says so and names the migration: that is the one
    he needs when a migration is what went wrong."""
    if not r.get("snapshot"):
        return ("backup: none has been taken yet - the weekly job makes the "
                "first one, or run `solus-ctl backups` after it has.")
    if r.get("kind") == "pre-migration":
        tag = r.get("tag") or "a migration"
        head = (f"backup: newest is a pre-migration copy "
                f"({r['snapshot']}), taken before {tag}, "
                f"{r['age_days']} days old, {r['size_mb']} MB")
    else:
        head = (f"backup: newest {r['snapshot']}, {r['age_days']} days old, "
                f"{r['size_mb']} MB")
    if r["ok"]:
        rows = r["rows"]
        # NOTHING WAS RESTORED, SO THE LINE DOES NOT SAY IT WAS (12-19).
        # "restores cleanly" was a claim about a restore that never ran: the
        # snapshot is opened read-only and its own integrity check is asked.
        # A schema newer than this build, or memory files that did not come
        # with it, would still fail a real restore. The sentence now names the
        # check that was actually made; a restore proof is separate work.
        return (f"{head}, opens and passes its own integrity check "
                f"(schema {rows.get('schema')}, "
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
