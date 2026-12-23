"""Import the facts sitting in a parked WAL, without ever touching the live file.

WHY THIS EXISTS. When a process finds its -wal deleted or replaced under it, it
copies the bytes into data/orphans/ and reconnects. Those bytes are the only
copy of what it committed and nobody else saw, and until now they were kept and
never read: memory he believes is stored, sitting in a file.

THE DANGEROUS PART, MEASURED RATHER THAN ASSUMED (12-19). A parked WAL dropped
next to a database that has since moved on does not error - SQLite accepts it
and silently rolls the database back to the WAL's point in time. Measured: a
copy went from 31 rows to 1, no warning. So:

  NOTHING HERE EVER WRITES A WAL NEXT TO THE LIVE DATABASE.

The parked WAL is replayed into a scratch copy of the live database, in a
temporary directory. The copy is migrated so its schema matches this build,
read, and thrown away. Only rows the live store does not already have are
inserted, each with its provenance, so a second run of the same file imports
nothing and an empty diff writes nothing at all.

WHAT IT DOES NOT DO: it does not repair, merge or reconcile. A row is either
already in the live store (by its text, which is the whole fact) or it is
inserted. Anything it cannot read is reported, not guessed.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import time

#: the columns a memory row carries that are worth carrying over
_MEM_COLS = ("kind", "status", "text", "ts", "source", "trust",
             "source_message_id", "turn_seq", "chat_id")


def _read_rows(db_path: str, data_dir: str = "") -> list:
    """Every memory row in the scratch copy, after the migrations have run."""
    from . import migrations
    con = sqlite3.connect(db_path)
    try:
        try:
            # the copy may be older than this build; bring it up so the
            # columns read below exist. A copy that cannot migrate is still
            # read as it is, because the memory columns predate every
            # migration this store has.
            migrations.apply(con, db_path, os.path.dirname(db_path) or ".", "")
        except Exception:        # noqa: BLE001 - an older copy still reads
            pass
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            "SELECT " + ", ".join(_MEM_COLS) + " FROM memory").fetchall()]
    finally:
        con.close()


def _scratch_copy(data_dir: str) -> tuple:
    """A throwaway directory holding the live database, copied consistently."""
    tmp = tempfile.mkdtemp(prefix="solus-walimport-")
    live = os.path.join(data_dir, "stick.db")
    copy = os.path.join(tmp, "stick.db")
    src = _live_connect(data_dir)
    # READERS BLOCK WRITERS IN A ROLLBACK JOURNAL (main 12-19): in WAL a reader
    # never stops the agent writing, but with the journal-mode switch on, this
    # backup holds a shared lock for as long as it copies. The copy is of a
    # few hundred kilobytes, and the timeout is short so that a busy agent
    # makes this fail fast rather than stall it.
    try:
        src.execute("PRAGMA busy_timeout=500")
    except sqlite3.Error:
        pass
    try:
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return tmp, copy


def _live_texts(store) -> set:
    return {r["text"] for r in store.db.execute(
        "SELECT text FROM memory").fetchall()}


def _live_connect(data_dir: str):
    """A connection to the live database that creates nothing in its directory.

    MEASURED, NOT ASSUMED (12-19): a plain mode=ro connection to a quiet WAL
    database CREATES stick.db-shm and stick.db-wal in the data dir. On this box
    that is the exact class of file that has been biting all night, so a dry
    run must not make them. Three cases, chosen from what is on disk:

      - a live writer is there (-shm exists): mode=ro joins it, creates nothing
        new, and sees the writer's committed frames.
      - the store is quiet with no uncheckpointed WAL: immutable=1 reads it
        without locks, without -shm and without -wal.
      - the store is quiet but a WAL is sitting there (a crash): immutable=1
        would read stale pages and miss the WAL, so mode=ro is used and the
        -shm it creates is the price of reading the truth.
    """
    path = os.path.join(data_dir, "stick.db")
    shm = path + "-shm"
    wal = path + "-wal"
    try:
        wal_bytes = os.path.getsize(wal)
    except OSError:
        wal_bytes = 0
    if os.path.exists(shm) or wal_bytes > 0:
        return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2.0)
    return sqlite3.connect("file:%s?immutable=1" % path, uri=True, timeout=2.0)


def _live_texts_readonly(data_dir: str) -> set:
    """The live store's facts, read without opening the store.

    A DRY RUN MUST NOT BE A WRITER (main 12-19). The first version of this
    opened a Store - the full read-write store, with its migrations and its
    boot repair - to answer a question whose whole point is that nothing is
    being changed. Two bad endings: against a live box the claim refuses it and
    the operator learns nothing, and against a stopped box it can apply a
    migration or a repair while calling itself a dry run. So a dry run reads
    through a mode=ro connection and never constructs a Store at all.
    """
    con = _live_connect(data_dir)
    try:
        return {r[0] for r in con.execute("SELECT text FROM memory").fetchall()}
    except sqlite3.Error:
        return set()
    finally:
        con.close()


def import_one(target, wal_path: str, dry_run: bool = True) -> dict:
    """target is a Store (the write path) or a data_dir (a dry run)."""
    """Replay one parked WAL into a scratch copy and import what is missing."""
    out = {"file": os.path.basename(wal_path), "bytes": 0, "rows_in_wal": 0,
           "missing": 0, "imported": 0, "skipped": 0, "dry_run": dry_run,
           "error": ""}
    try:
        out["bytes"] = os.path.getsize(wal_path)
    except OSError as e:
        out["error"] = "unreadable: %s: %s" % (type(e).__name__, e)
        return out
    if not out["bytes"]:
        out["error"] = "empty file: nothing to import"
        return out
    try:
        with open(wal_path, "rb") as fh:
            magic = fh.read(4)
    except OSError as e:
        out["error"] = "unreadable: %s: %s" % (type(e).__name__, e)
        return out
    if magic not in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"):
        # SQLite IGNORES a WAL it does not recognise, so a wrong file would
        # otherwise come back as "no rows found" - a clean-looking nothing.
        out["error"] = ("not a SQLite WAL (header %r): nothing was read"
                        % magic)
        return out
    data_dir = target if isinstance(target, str) else target.data_dir
    if dry_run and not isinstance(target, str):
        # a Store was handed in but this is a dry run: still do not write
        # through it, and read the facts from a read-only connection
        target = data_dir
    tmp, copy = _scratch_copy(data_dir)
    try:
        # THE ONLY PLACE A PARKED WAL IS PUT NEXT TO A DATABASE, and the
        # database is a copy that is deleted below whatever happens.
        shutil.copy(wal_path, copy + "-wal")
        rows = _read_rows(copy, tmp)
    except sqlite3.Error as e:
        out["error"] = "the copy would not read: %s: %s" % (type(e).__name__, e)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out["rows_in_wal"] = len(rows)
    live = (_live_texts_readonly(data_dir) if isinstance(target, str)
            else _live_texts(target))
    fresh = [r for r in rows if (r.get("text") or "") not in live]
    out["missing"] = len(fresh)
    out["skipped"] = len(rows) - len(fresh)
    if dry_run or not fresh:
        return out
    store = target
    for r in fresh:
        # THROUGH THE STORE'S OWN PATH, NOT A RAW INSERT (12-19): the index is
        # kept by whatever mechanism the build has - hand-written statements on
        # some branches, triggers on others - and only remember() is correct on
        # both. A raw insert here would be findable by id and invisible to
        # search, which is the defect the index work exists to remove.
        mid = store.remember(r.get("kind") or "fact", r.get("text") or "",
                             source="imported:" + out["file"],
                             trust=r.get("trust") or "owner",
                             source_message_id=r.get("source_message_id"))
        if not mid:
            out["skipped"] += 1
            continue
        # the original time and chat, so the fact does not claim to be said
        # today, and the provenance row keeps its source
        store.db.execute(
            "UPDATE memory SET ts=?, turn_seq=?, chat_id=?, source=?"
            " WHERE id=?",
            (r.get("ts") or time.time(), r.get("turn_seq") or 0,
             r.get("chat_id"), "imported:" + out["file"], mid))
        out["imported"] += 1
    store.db.commit()
    _rec = {k: out[k] for k in ("file", "bytes", "rows_in_wal", "missing",
                                "imported", "skipped")}
    _rec["at"] = time.time()
    store.kv_set("memory_import_last", json.dumps(_rec, sort_keys=True))
    return out


def import_all(target, data_dir: str = "", dry_run: bool = True) -> dict:
    """Every parked WAL under data/orphans/, oldest first.

    target is a Store for the write path, or a data_dir for a dry run."""
    base = data_dir or (target if isinstance(target, str) else target.data_dir)
    d = os.path.join(base, "orphans")
    try:
        names = sorted(n for n in os.listdir(d)
                       if not n.endswith((".json", ".part")))
    except OSError:
        return {"files": [], "imported": 0, "missing": 0, "dry_run": dry_run}
    out = {"files": [], "imported": 0, "missing": 0, "dry_run": dry_run}
    for name in names:
        got = import_one(target, os.path.join(d, name), dry_run=dry_run)
        out["files"].append(got)
        out["imported"] += got["imported"]
        out["missing"] += got["missing"]
    return out
