"""Compare a parked WAL's whole database against the live one, read-only.

"missing 0" in the importer means no MEMORY row is lost. A WAL carries pages of
every table, so that is not the same as nothing being lost: a log, a job
record, a conversation could be in those frames and nowhere else. This answers
the whole-database question without opening the store for writing:

  for each parked WAL
    replay it into a scratch copy of the live database (temp dir, deleted)
    for every table in the copy, compare against the live store:
      rows in the copy that the live store does not have  <- the loss
      rows in the live store that the copy does not have  <- later writes,
                                                             not a loss
    match by rowid where the table has one, else by the row's content

The live store is read through walimport._live_connect, which creates nothing
in the data dir when it can avoid it.
"""
import os
import sqlite3
import tempfile

from . import walimport


def _tables(con) -> list:
    return [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]


def _cols(con, table: str) -> list:
    try:
        return [r[1] for r in con.execute(
            'PRAGMA table_info("%s")' % table).fetchall()]
    except sqlite3.Error:
        return []


def _rows(con, table: str) -> dict:
    """key -> row tuple. The key is the table's id column when it has one,
    otherwise its rowid, otherwise its position: comparing by CONTENT alone
    would call an updated row a lost one."""
    cols = _cols(con, table)
    key = "id" if "id" in cols else ("k" if "k" in cols else "")
    try:
        if key:
            cur = con.execute('SELECT %s, * FROM "%s"' % (key, table))
            return {str(r[0]): tuple(r[1:]) for r in cur.fetchall()}
        cur = con.execute('SELECT rowid, * FROM "%s"' % table)
        return {str(r[0]): tuple(r[1:]) for r in cur.fetchall()}
    except sqlite3.Error:
        pass
    try:
        cur = con.execute('SELECT * FROM "%s"' % table)
        return {str(i): tuple(r) for i, r in enumerate(cur.fetchall())}
    except sqlite3.Error:
        return {}


def compare_one(data_dir: str, wal_path: str) -> dict:
    out = {"file": os.path.basename(wal_path), "bytes": 0, "tables": {},
           "differing": [], "error": ""}
    try:
        out["bytes"] = os.path.getsize(wal_path)
    except OSError as e:
        out["error"] = "unreadable: %s" % type(e).__name__
        return out
    tmp, copy = walimport._scratch_copy(data_dir)
    try:
        import shutil
        shutil.copy(wal_path, copy + "-wal")
        got = sqlite3.connect(copy)
        try:
            got.row_factory = None
            copy_tables = _tables(got)
            copy_rows = {t: _rows(got, t) for t in copy_tables}
        finally:
            got.close()
    except sqlite3.Error as e:
        out["error"] = "the copy would not read: %s: %s" % (
            type(e).__name__, e)
        return out
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    live = walimport._live_connect(data_dir)
    try:
        live_tables = set(_tables(live))
        for t in copy_tables:
            c = copy_rows[t]
            if t not in live_tables:
                out["tables"][t] = {"in_wal": len(c), "in_live": None,
                                    "missing": len(c),
                                    "note": "the table does not exist live"}
                out["differing"].append(t)
                continue
            l = _rows(live, t)
            # BY KEY, THEN BY CONTENT (12-19): a row present in both whose
            # value changed after the WAL is an update, not a loss. Only a key
            # the live store does not have at all is missing.
            missing = [k for k in c if k not in l]
            changed = [k for k in c if k in l and c[k] != l[k]]
            later = [k for k in l if k not in c]
            out["tables"][t] = {"in_wal": len(c), "in_live": len(l),
                                "missing": len(missing),
                                "changed": len(changed),
                                "later": len(later),
                                "missing_keys": missing[:5],
                                "changed_keys": changed[:5]}
            if missing:
                out["differing"].append(t)
    finally:
        live.close()
    return out


def compare_all(data_dir: str) -> dict:
    d = os.path.join(data_dir, "orphans")
    try:
        names = sorted(n for n in os.listdir(d)
                       if not n.endswith((".json", ".part")))
    except OSError:
        return {"files": [], "differing": []}
    files = [compare_one(data_dir, os.path.join(d, n)) for n in names]
    differing = sorted({t for f in files for t in f["differing"]})
    return {"files": files, "differing": differing}
