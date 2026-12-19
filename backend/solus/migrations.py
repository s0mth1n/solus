"""Schema versions: the store moves forward one numbered migration at a time.

The store already added columns as it went, blindly, on every open. That has
no version, no order and no way back. This gives it all three:

  * the database records its schema version in `PRAGMA user_version`
  * every change is a numbered migration, applied in order, once, each inside
    its own transaction
  * a migration that fails rolls back and leaves the store at the version it
    was, naming the migration and the error
  * a store written by a newer build refuses to open with one plain line,
    instead of being half-mangled by an older one
  * a migration that changes data takes a verified backup first, and says
    where it is
  * only the last migration has a way down; anything further needs a restore

Nothing here runs on the turn path: it runs once, on open.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time

CURRENT = 8          # the schema version this build writes


class MigrationError(Exception):
    """A migration failed. The store is at `version` and says which one."""

    def __init__(self, version: int, name: str, error: str):
        self.version = version
        self.name = name
        self.error = error
        super().__init__(
            f"schema migration {version} ({name}) failed: {error}. "
            f"The store is still at version {version - 1} and nothing in it "
            f"was changed by that migration.")


class TooNew(Exception):
    """The database was written by a newer build than this one."""

    def __init__(self, found: int, known: int = CURRENT):
        self.found = found
        self.known = known
        super().__init__(
            f"this database is at schema version {found}, and this build "
            f"knows {known}. Open it with the build that wrote it, or "
            f"restore a backup; this build will not touch it.")


class SchemaError(Exception):
    """The store is missing a column this build needs, and it could not be
    added on open. Raised at start, naming the column, so a broken store
    fails once and plainly instead of failing every turn with
    "no column named ..."."""

    def __init__(self, missing):
        self.missing = list(missing)
        super().__init__(
            "this store is missing " + ", ".join(self.missing)
            + ", which this build needs and could not add on open. The "
              "reason it could not is in data/log.jsonl; restore the newest "
              "backup, or start the build that wrote this store, rather than "
              "running one that cannot read it.")

class NeedRestore(Exception):
    """A downgrade further than the last migration: restore instead."""

    def __init__(self, to: int, backup: str = ""):
        self.to = to
        self.backup = backup
        msg = (f"there is no down path to schema version {to}: only the last "
               f"migration can be undone. Restore the database instead")
        msg += f" (the newest pre-migration backup is {backup})." if backup \
            else "."
        super().__init__(msg)


# ------------------------------------------------------------------ helpers
def version(db) -> int:
    try:
        return int(db.execute("PRAGMA user_version").fetchone()[0])
    except (sqlite3.Error, TypeError):
        return 0


def _set_version(db, v: int) -> None:
    # PRAGMA does not take a bound parameter
    db.execute(f"PRAGMA user_version={int(v)}")


def _columns(db, table: str) -> set:
    try:
        return {str(r[1]) for r in db.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _schema_columns(schema: str):
    """(table, column, ddl) for every column SCHEMA declares, in order."""
    for block in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\);",
                            schema, re.S):
        table, body = block
        for line in body.splitlines():
            ddl = line.split("--")[0].strip().rstrip(",").strip()
            if not ddl:
                continue
            col = ddl.split()[0]
            if col.upper() in ("PRIMARY", "FOREIGN", "UNIQUE", "CHECK"):
                continue
            yield table, col, ddl


def add_missing_columns(db, schema: str) -> list:
    """Add every column SCHEMA declares that a stored table lacks. Returns
    the ones added, as "table.column".

    IDEMPOTENT BY CONSTRUCTION: each column is asked of the real table
    (PRAGMA table_info), never of the version number. The version records
    which data migrations have run; it cannot record which columns a store
    has, because a column can be added to SCHEMA without a migration and
    CREATE TABLE IF NOT EXISTS leaves an existing table alone. That gap is
    what took a live box down (tasks.depth, 12-16): the store was already at
    this build's version, so nothing was pending, so the column never
    arrived, and every turn died on "table tasks has no column named depth"."""
    added = []
    seen = {}               # one PRAGMA per table, not one per column
    for table, col, ddl in _schema_columns(schema):
        if table not in seen:
            seen[table] = _columns(db, table)
        have = seen[table]
        if not have or col in have:
            continue        # no such table, or the column is already there
        try:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
        except sqlite3.OperationalError as first:
            # THE RETRY IS FOR ONE CASE, NOT EVERY FAILURE (12-17): a NOT NULL
            # column declared with no DEFAULT, which a table that already
            # holds rows cannot take. It used to catch every OperationalError,
            # so a locked, read-only or corrupt store was tried twice too. The
            # store counts each failed write, so one real failure arrived as
            # n=1 then n=2, and the user-facing line fires at n==3, which is a
            # doubled failure reaching it with half the evidence. And the
            # second attempt's message could replace the first one's, so the
            # error he would read was the wrong one. Now only that case
            # retries, the retry is traced on its own line, and the failure
            # that is raised is the first one.
            if "NOT NULL" not in ddl.upper() or "DEFAULT" in ddl.upper():
                raise
            trace = getattr(getattr(db, "_store", None), "_log_line", None)
            if callable(trace):
                try:
                    trace("schema_alter_retried", table=table, column=col,
                          err=str(first)[:120])
                except Exception:   # noqa: BLE001 - a trace never blocks
                    pass
            try:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {ddl} DEFAULT ''")
            except sqlite3.OperationalError as second:
                raise first from second
        added.append(f"{table}.{col}")
    return added


def missing_columns(db, schema: str) -> list:
    """Every column SCHEMA declares that an existing table lacks. Empty means
    the store can be read by this build."""
    out = []
    seen = {}               # one PRAGMA per table, not one per column
    for table, col, _ddl in _schema_columns(schema):
        if table not in seen:
            seen[table] = _columns(db, table)
        have = seen[table]
        if have and col not in have:
            out.append(f"{table}.{col}")
    return out


def backup(db_path: str, data_dir: str, tag: str) -> str:
    """A verified copy of the database before a migration that changes data.
    sqlite's own backup API, so a WAL with uncommitted pages is consistent.
    Returns the path, or '' when it could not be made (the caller then
    refuses to migrate, rather than migrating without a way back)."""
    bdir = os.path.join(data_dir, "backups")
    try:
        os.makedirs(bdir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dst = os.path.join(bdir, f"pre-migration-{tag}-{stamp}.db")
        # READ-ONLY, LIKE EVERY OTHER INSPECTOR (main 12-17): this runs on
        # the LIVE data dir while the agent may still be running it (install.sh
        # runs --migrate before the restart), and it only needs to read. A
        # read-only source backs up just as well and cannot change anything on
        # the way out - the same reason the snapshot and the upgrade preflight
        # already open this way.
        src = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
        try:
            out = sqlite3.connect(dst)
            try:
                src.backup(out)
            finally:
                out.close()
        finally:
            src.close()
        probe = sqlite3.connect(dst)
        try:
            ok = probe.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            probe.close()
        if not ok:
            return ""
        # A COPY THE APP CANNOT READ IS NOT A WAY BACK (12-17). This runs as
        # root at install time, so the copy was root:root 0600 while the app -
        # which is what puts a copy back, in store._restore_backup - runs as
        # solus and could not open it. The backup check then reported the
        # rollback net as broken, and it was right about the product and wrong
        # about the file. Hand the copy to whoever owns the data dir, and keep
        # it private to that account.
        try:
            owner = os.stat(data_dir)
            # THE NEW COPY AND THE COPIES ALREADY THERE, ONE RULE (12-17).
            # This path runs as root at install time, so the copy was
            # root:root 0600 while the app - which is what puts a copy back,
            # in store._restore_backup - runs as solus and could not open it.
            # The same mistake left the existing pre-migration copies
            # unreadable, and the one he needs may be one of them, so the
            # folder is repaired with the copy: anything it cannot hand over is
            # left alone and the check will name it.
            for name in sorted(os.listdir(bdir)):
                if not name.endswith(".db"):
                    continue
                path = os.path.join(bdir, name)
                try:
                    st = os.stat(path)
                    if st.st_uid != owner.st_uid \
                            or (st.st_mode & 0o777) != 0o600:
                        os.chown(path, owner.st_uid, owner.st_gid)
                        os.chmod(path, 0o600)
                except OSError:
                    continue
        except OSError:          # not root, or a filesystem that says no:
            pass                 # the copy is still a copy, and still checked
        return dst
    except (sqlite3.Error, OSError):
        return ""


def has_data(db) -> bool:
    """Does this database hold anything worth copying? A brand-new store
    (just created from SCHEMA) has nothing to lose, so a data migration on
    it does not take a backup; a store with rows in it always does.

    FTS5 shadow tables are not his data: they hold the index, and the moment
    the virtual table exists they hold rows of their own. Counting them made
    a store created a second ago look like one with history in it, so every
    new install logged an upgrade notice for migrations that were about to
    run on nothing, and took a backup of nothing.
    """
    try:
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")]
    except sqlite3.Error:
        return False
    for table in tables:
        if "_fts_" in table:          # an FTS5 index, not a row of his
            continue
        try:
            if db.execute(f"SELECT 1 FROM \"{table}\" LIMIT 1").fetchone():
                return True
        except sqlite3.Error:
            continue
    return False


def newest_backup(data_dir: str) -> str:
    bdir = os.path.join(data_dir, "backups")
    try:
        names = sorted(f for f in os.listdir(bdir)
                       if f.startswith("pre-migration-") and f.endswith(".db"))
    except OSError:
        return ""
    return os.path.join(bdir, names[-1]) if names else ""


# ----------------------------------------------------------------- migration 1
def _baseline(db, schema: str) -> None:
    """Adopt whatever is there: any column the current schema declares but a
    stored table lacks is added with its declared DDL. CREATE TABLE IF NOT
    EXISTS (already run before this) covers new tables; this covers new
    columns on tables that predate them, which is what every old solus.db
    needs before any later migration can touch it."""
    added = add_missing_columns(db, schema)
    # the search index is derived: rebuild it for rows that predate it
    try:
        db.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
    except sqlite3.Error:
        pass
    return added


# ----------------------------------------------------------------- migration 2
def _delivered(db, schema: str = "") -> None:
    """tasks.delivered: before this column existed, the done path delivered
    inline. Marking old done tasks delivered keeps the new outbox from
    re-sending work he asked for days ago."""
    if "delivered" not in _columns(db, "tasks"):
        return
    db.execute("UPDATE tasks SET delivered=1 WHERE status='done'")


# ----------------------------------------------------------------- migration 3
def _ack_sent(db, schema: str = "") -> None:
    """tasks.ack_sent: pre-upgrade tasks were never acked through the new
    path, so announcing them at boot would be a burst of lines."""
    if "ack_sent" not in _columns(db, "tasks"):
        return
    db.execute("UPDATE tasks SET ack_sent=1")


def _ack_sent_down(db, schema: str = "") -> None:
    """Undoing 3 makes the ack path treat old tasks as unacked again, which
    costs a burst of lines at the next boot. It loses no data, which is why
    it is the one that has a way down."""
    if "ack_sent" in _columns(db, "tasks"):
        db.execute("UPDATE tasks SET ack_sent=0")


# ----------------------------------------------------------------- migration 4
def _memory_chat(db, schema: str = "") -> None:
    """memory.chat_id and memory.words: the chat a fact was said in and his
    own words as he said them.

    A database that does not exist yet gets both from the schema text. An
    existing one does not: the schema is only read when the table is created,
    and a store already at version 3 has a memory table without these
    columns. That is what makes this a numbered migration rather than a line
    in CREATE TABLE - the schema text alone reaches no store that has ever
    been opened before."""
    have = _columns(db, "memory")
    if not have:
        return
    for col, ddl in (("chat_id", "chat_id TEXT"), ("words", "words TEXT")):
        if col not in have:
            db.execute(f"ALTER TABLE memory ADD COLUMN {ddl}")


def _memory_chat_down(db, schema: str = "") -> None:
    """Undoing 4 drops the two columns and the attribution with them. The
    facts themselves are untouched: what is lost is where each one was said,
    which is what the columns held."""
    have = _columns(db, "memory")
    for col in ("words", "chat_id"):
        if col in have:
            try:
                db.execute(f"ALTER TABLE memory DROP COLUMN {col}")
            except sqlite3.Error:
                pass


# ----------------------------------------------------------------- migration 5
PHOTO_CACHE_DDL = """CREATE TABLE IF NOT EXISTS photo_cache (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT NOT NULL UNIQUE,
  conversation TEXT NOT NULL,
  message_id TEXT,
  bytes INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL
)"""


def _photo_cache(db, schema: str = "") -> None:
    """photo_cache: the manifest that gives a kept photo a lifetime.

    A table rather than a folder convention, because the question the cleaner
    has to answer - can a live conversation still reference this file? - is a
    row, not a filename. A store that already exists does not read the schema
    text again, so this is a numbered migration as well as a line in the
    schema."""
    db.execute(PHOTO_CACHE_DDL)
    db.execute("CREATE INDEX IF NOT EXISTS idx_photo_cache_conv"
               " ON photo_cache(conversation)")


def _photo_cache_down(db, schema: str = "") -> None:
    db.execute("DROP TABLE IF EXISTS photo_cache")


# ----------------------------------------------------------------- migration 6
def _memory_standing(db, schema: str = "") -> None:
    """memory.standing: a fact that stays true until something changes it.

    THE COLUMN WENT INTO SCHEMA FIRST AND NOWHERE ELSE (12-19). The argument
    for that was that the adoption pass runs on every open, so a store that
    already exists would get the column without a migration. The argument
    holds for one path and one only - an open that runs adoption - and
    adoption is a general sweep whose failure is a log line, not a version.
    Every read-only open runs no DDL at all, and the schema text reaches no
    store that has ever been opened before. docs/MIGRATIONS.md states the
    rule this restores: a new column is a new numbered migration, not another
    branch of the baseline.

    A test found it rather than a box: test_memory_across_chats switches the
    adoption pass off to prove migration 4 carries chat_id and words, and
    with adoption off nothing could bring standing, so the store would not
    open at all."""
    have = _columns(db, "memory")
    if not have or "standing" in have:
        return
    # NOT NULL with a DEFAULT, so a table that already holds rows takes it
    db.execute("ALTER TABLE memory ADD COLUMN standing INTEGER NOT NULL"
               " DEFAULT 0")


def _memory_standing_down(db, schema: str = "") -> None:
    """Undoing 6 drops the flag. No fact is touched: what is lost is the
    difference between a debt and a dated arrangement, so every row goes back
    to fading on its age."""
    if "standing" in _columns(db, "memory"):
        try:
            db.execute("ALTER TABLE memory DROP COLUMN standing")
        except sqlite3.Error:
            pass


# ----------------------------------------------------------------- migration 7
def _watches_created(db, schema: str = "") -> None:
    """watches.created: when a watch was armed, and what to do about the ones
    armed before the column existed.

    THE COLUMN ALONE IS NOT ENOUGH ON A REAL BOX (12-19). Every watch that
    existed before this column carried 0, and 0 means "unknown age, leave it
    alone" - so the stale watches the change is about were exactly the ones it
    skipped, and the promise behind them stayed unkept. The backfill dates an
    old watch from its last fire, or from this upgrade when it never fired.
    That is the only evidence there is, and it is real evidence: a watch that
    last fired forty days ago is quiet by any reading.

    WHAT IS STILL LEFT ALONE: a row that carries 0 after this migration - one
    an older binary inserts later, or one written by hand - because there is
    genuinely nothing to date it from, and an invented age would end a watch
    that may have been armed a minute ago."""
    have = _columns(db, "watches")
    if not have:
        return
    if "created" not in have:
        db.execute("ALTER TABLE watches ADD COLUMN created REAL NOT NULL"
                   " DEFAULT 0")
    db.execute(
        "UPDATE watches SET created = COALESCE(NULLIF(last_fired, 0), ?)"
        " WHERE created = 0", (time.time(),))


def _watches_created_down(db, schema: str = "") -> None:
    """Undoing 7 drops the column. What is lost is every watch's age, so
    nothing can end on quiet any more - the behaviour the migration brought,
    not any watch itself."""
    if "created" in _columns(db, "watches"):
        try:
            db.execute("ALTER TABLE watches DROP COLUMN created")
        except sqlite3.Error:
            pass


def _messages_archived(db, schema: str = "") -> None:
    """messages.archived: the column that lets him undo an exchange.

    NOTHING IS DELETED AND NOTHING IS REWRITTEN (12-19, row 143): the column
    only says a row is out of the next turn and out of the fold. The task
    ledger and its obligation rows are not touched by this migration or by the
    undo that uses it."""
    have = _columns(db, "messages")
    if not have or "archived" in have:
        return
    db.execute("ALTER TABLE messages ADD COLUMN archived INTEGER NOT NULL"
               " DEFAULT 0")


def _messages_archived_down(db, schema: str = "") -> None:
    if "archived" in _columns(db, "messages"):
        try:
            db.execute("ALTER TABLE messages DROP COLUMN archived")
        except sqlite3.Error:
            pass


# ------------------------------------------------------------------- the list
class Migration:
    def __init__(self, version: int, name: str, up, *, data: bool = False,
                 down=None, what: str = ""):
        self.version = version
        self.name = name
        self.up = up
        self.data = data
        self.down = down
        self.what = what


MIGRATIONS = [
    Migration(1, "baseline", _baseline, data=False, what=(
        "add every column the current schema declares that the stored "
        "table lacks, and rebuild the derived memory index")),
    Migration(2, "tasks.delivered", _delivered, data=True, what=(
        "mark tasks already done as delivered, so the outbox does not "
        "re-send them")),
    Migration(3, "tasks.ack_sent", _ack_sent, data=True, down=_ack_sent_down,
              what="mark pre-upgrade tasks as acked, so a boot is not a "
                   "burst of announcements"),
    Migration(4, "memory.chat_id", _memory_chat, data=False,
              down=_memory_chat_down, what=(
                  "give every stored fact the chat it was said in and his own "
                  "words, so an answer can say where a fact came from")),
    Migration(5, "photo_cache", _photo_cache, data=False,
              down=_photo_cache_down, what=(
                  "a manifest for photos kept so they can be looked at twice, "
                  "so the cache has a lifetime and a clear can delete them")),
    Migration(6, "memory.standing", _memory_standing, data=False,
              down=_memory_standing_down, what=(
                  "give every stored fact the flag that says it stays true "
                  "until something changes it, so a debt is still there in "
                  "March instead of fading like a dated arrangement")),
    Migration(7, "watches.created", _watches_created, data=True,
              down=_watches_created_down, what=(
                  "date every watch from its last fire, or from this upgrade "
                  "if it never fired, so a watch that never changes ends after "
                  "14 quiet days instead of being polled for ever")),
    Migration(8, "messages.archived", _messages_archived, data=False,
              down=_messages_archived_down, what=(
                  "give every stored message the flag that takes it out of "
                  "the next turn and out of the fold, so he can undo an "
                  "exchange in plain words without anything being deleted")),
]


def _begin(db) -> None:
    """BEGIN IMMEDIATE on a connection that may already be mid-transaction.

    The store runs its statements without autocommit, so any write it made
    since the last commit leaves an implicit transaction open - boot does,
    and the undo then failed with "cannot start a transaction within a
    transaction" on a store that had nothing wrong with it. That pending work
    is the store's own and it is finished, so it is committed first: a
    schema change must not share a transaction with statements it did not
    issue and cannot roll back. Both directions go through here, because the
    upgrade had the same shape and would have failed the same way on a
    connection with work in flight."""
    con = getattr(db, "_raw", db)
    if getattr(con, "in_transaction", False):
        db.execute("COMMIT")
    db.execute("BEGIN IMMEDIATE")


def _by_version() -> dict:
    return {m.version: m for m in MIGRATIONS}


def pending(found: int) -> list:
    return [m for m in MIGRATIONS if m.version > found]


# --------------------------------------------------------------------- apply
def apply(db, db_path: str, data_dir: str, schema: str) -> dict:
    """Bring the store to CURRENT. Returns {from, to, applied, backup,
    failed}. Raises TooNew before touching anything."""
    found = version(db)
    if found > CURRENT:
        raise TooNew(found)
    todo = pending(found)
    out = {"from": found, "to": found, "applied": [], "backup": "",
           "failed": None}
    if not todo:
        return out
    for m in todo:
        # a data migration takes a verified backup first; if the backup
        # cannot be made, the migration does not run. A brand-new database
        # has nothing to lose, so it is not copied.
        if m.data and has_data(db):
            path = backup(db_path, data_dir, f"v{m.version}")
            if not path:
                out["failed"] = {"version": m.version, "name": m.name,
                                 "error": "no backup could be taken, so the "
                                          "migration did not run"}
                raise MigrationError(m.version, m.name,
                                     "a backup could not be taken")
            out["backup"] = path
        try:
            _begin(db)
            # A MIGRATION THAT ADOPTS COLUMNS SAYS WHICH ONES (gate, 12-16):
            # the baseline is one caller of the adoption pass and the open is
            # the other, so a store whose columns arrived through a migration
            # had nothing recorded and the doctor could not name them later.
            did = m.up(db, schema)
            if isinstance(did, list) and did:
                out.setdefault("columns_added", [])
                for c in did:
                    if c not in out["columns_added"]:
                        out["columns_added"].append(c)
            _set_version(db, m.version)
            db.execute("COMMIT")
        except Exception as e:      # noqa: BLE001
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            # the rollback puts the version back with the data it had
            err = f"{type(e).__name__}: {e}"
            out["failed"] = {"version": m.version, "name": m.name,
                             "error": err}
            raise MigrationError(m.version, m.name, err)
        out["applied"].append({"version": m.version, "name": m.name,
                               "what": m.what})
        out["to"] = m.version
    return out


def downgrade(db, db_path: str, data_dir: str) -> dict:
    """Undo the last migration, and only the last one. Anything further is a
    restore, said plainly."""
    found = version(db)
    if found == 0:
        raise NeedRestore(0, newest_backup(data_dir))
    if found < CURRENT:
        # ONLY THE NEWEST STEP IS REVERSIBLE. A second undo would walk a
        # schema the migrations below it were never written to walk back
        # through, so it says so instead: that is a restore, and the message
        # names the backup. (Migration 3 keeps its own down path for the
        # build where it was the newest, but no downgrade reaches it here.)
        raise NeedRestore(found - 1, newest_backup(data_dir))
    m = _by_version().get(found)
    if m is None or m.down is None:
        raise NeedRestore(found - 1, newest_backup(data_dir))
    path = backup(db_path, data_dir, f"down-v{found}")
    if not path:
        raise MigrationError(found, m.name, "a backup could not be taken")
    try:
        _begin(db)
        m.down(db, "")
        _set_version(db, found - 1)
        db.execute("COMMIT")
    except Exception as e:      # noqa: BLE001
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise MigrationError(found, m.name, f"{type(e).__name__}: {e}")
    return {"from": found, "to": found - 1, "backup": path,
            "undone": m.name}


def describe() -> list[dict]:
    return [{"version": m.version, "name": m.name, "what": m.what,
             "data": m.data, "has_down": m.down is not None}
            for m in MIGRATIONS]
