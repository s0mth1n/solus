"""Upgrading a running install, and going back if it goes wrong.

An upgrade has three things to get right, and this module owns all three:

1. **Know before touching anything.** A migration that cannot run must be
   found *before* the code changes, not after the service fails to start.
   `preflight()` copies the live database and runs the new build's migrations
   against the copy, so a failure costs nothing: the install stays on the old
   version, still running, and the line says which migration and why.

2. **Record where it came from.** `record_previous()` writes
   `.previous-version` next to the code: the release number, the build, the
   revision, the schema version, and the pre-migration backup if one was
   taken. A rollback needs all five to be honest about what it can restore.

3. **Put it back with the same data.** `rollback_plan()` decides between two
   real cases: the old build can read the current schema, so only the code
   goes back; or the schema moved forward and the old build would refuse to
   open it (TooNew), so the pre-migration backup is restored as well. It says
   which, before doing either.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile

STATE_FILE = ".previous-version"


def _read(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def state(data_dir: str) -> dict:
    """What the data dir records about the last upgrade."""
    return _read(os.path.join(data_dir, STATE_FILE))


def record_previous(data_dir: str, *, version: str, build: str,
                    revision: str, schema: int, backup: str = "") -> str:
    path = os.path.join(data_dir, STATE_FILE)
    with open(path, "w") as f:
        json.dump({"version": version, "build": build, "revision": revision,
                   "schema": int(schema), "backup": backup}, f, indent=2)
    return path


def current(data_dir: str) -> dict:
    """The version running now, and the schema the data dir is at."""
    from . import releases, migrations
    db = os.path.join(data_dir, "solus.db")
    schema = 0
    try:
        if os.path.exists(db):
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            try:
                schema = int(con.execute("PRAGMA user_version").fetchone()[0])
            finally:
                con.close()
    except sqlite3.Error:
        schema = -1
    return {"version": releases.version(), "build": releases.info()["build"],
            "schema": schema}


def preflight(data_dir: str, *, new_schema_text: str = "") -> dict:
    """Run the migrations a new build would run, against a copy of the live
    database. Nothing in the live data dir is touched.

    Returns {ok, from, to, pending: [...], failed: {version, name, error}}.
    `ok` is False when a migration would fail, and also when the copy cannot
    be made at all: an upgrade that cannot be proven must not run.
    """
    from . import migrations
    live = os.path.join(data_dir, "solus.db")
    out = {"ok": True, "from": 0, "to": 0, "pending": [], "failed": None}
    if not os.path.exists(live):
        # nothing to migrate: a first install is not an upgrade
        out["to"] = migrations.CURRENT
        return out
    tmp = tempfile.mkdtemp(prefix="solus-preflight-")
    copy = os.path.join(tmp, "solus.db")
    try:
        try:
            src = sqlite3.connect(f"file:{live}?mode=ro", uri=True,
                                  timeout=5.0)
            try:
                dst = sqlite3.connect(copy)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
        except sqlite3.Error as e:
            out["ok"] = False
            out["failed"] = {"version": 0, "name": "copy",
                             "error": f"{type(e).__name__}: {e}"}
            return out
        con = sqlite3.connect(copy)
        try:
            found = migrations.version(con)
            out["from"] = found
            todo = migrations.pending(found)
            out["pending"] = [{"version": m.version, "name": m.name,
                               "what": m.what, "data": m.data}
                              for m in todo]
            if not todo:
                out["to"] = found
                return out
            # apply on the copy; the live file is untouched either way
            try:
                migrations.apply(con, copy, tmp, new_schema_text)
            except migrations.MigrationError as e:
                out["ok"] = False
                out["failed"] = {"version": e.version, "name": e.name,
                                 "error": e.error}
                return out
            out["to"] = migrations.version(con)
        finally:
            con.close()
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rollback_plan(data_dir: str, *, old_schema: int | None = None) -> dict:
    """What a rollback would do, before it does it.

    {action: 'code' | 'restore' | 'none', reason, backup, from, to}
    """
    prev = state(data_dir)
    cur = current(data_dir)
    if not prev:
        return {"action": "none", "from": cur, "to": None,
                "reason": "no previous version recorded", "backup": ""}
    target_schema = prev.get("schema", 0)
    backup = prev.get("backup", "")
    if cur["schema"] > int(target_schema or 0) and backup:
        return {"action": "restore", "from": cur, "to": prev,
                "backup": backup,
                "reason": (f"the data is at schema {cur['schema']} and "
                           f"{prev.get('version')} reads {target_schema}, so "
                           f"the pre-migration backup goes back with the "
                           f"code")}
    if cur["schema"] > int(target_schema or 0):
        return {"action": "restore", "from": cur, "to": prev, "backup": "",
                "reason": (f"the data is at schema {cur['schema']} and "
                           f"{prev.get('version')} reads {target_schema}, and "
                           f"no pre-migration backup was recorded: restore "
                           f"one by hand")}
    return {"action": "code", "from": cur, "to": prev, "backup": "",
            "reason": ("the schema did not move forward, so only the "
                             "code goes back")}


def restore(backup: str, data_dir: str) -> str:
    """Put a pre-migration backup back as the live database. The current file
    is kept aside, never deleted: an upgrade that went wrong is evidence."""
    live = os.path.join(data_dir, "solus.db")
    if not backup or not os.path.exists(backup):
        raise FileNotFoundError(f"no backup at {backup!r}")
    probe = sqlite3.connect(backup)
    try:
        ok = probe.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        probe.close()
    if not ok:
        raise ValueError(f"the backup at {backup} does not pass its own "
                         f"integrity check")
    if os.path.exists(live):
        import time
        aside = f"{live}.replaced-{time.strftime('%Y%m%d-%H%M%S')}"
        os.replace(live, aside)
        for suf in ("-wal", "-shm"):
            if os.path.exists(live + suf):
                os.replace(live + suf, aside + suf)
    shutil.copy2(backup, live)
    return backup


def render_preflight(p: dict) -> str:
    """One line per thing that matters, before an upgrade runs."""
    if not p["pending"] and p["ok"]:
        return (f"upgrade: the data is already at schema {p['to']}, "
                f"nothing to migrate.")
    lines = []
    if p["pending"]:
        nums = ", ".join(str(m["version"]) for m in p["pending"])
        lines.append(f"upgrade: schema migrations {nums} are pending")
        for m in p["pending"]:
            lines.append(f"  {m['version']} {m['name']}: {m['what']}")
    if p["ok"]:
        lines.append(f"upgrade: they run cleanly on a copy of the database "
                     f"(schema {p['from']} -> {p['to']}), so the upgrade can "
                     f"go ahead")
    else:
        f = p["failed"] or {}
        lines.append(f"upgrade: migration {f.get('version')} "
                     f"({f.get('name')}) cannot run: {f.get('error')}. "
                     f"The install stays on the version it is running and "
                     f"nothing was changed.")
    return "\n".join(lines)
