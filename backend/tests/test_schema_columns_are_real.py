"""Every CREATE TABLE in the tree must give the migration reader real columns.

WHY THIS EXISTS (12-17, found while adding `memory_periods`): migrations.
_schema_columns reads each line inside a CREATE TABLE as a column definition,
skipping only a line whose first word is exactly PRIMARY, FOREIGN, UNIQUE or
CHECK. A table-level constraint WITH a bracket - `UNIQUE(kind, key)` - has
first word "UNIQUE(kind," so it is read as a COLUMN named "UNIQUE(kind," and
the adoption pass builds `ALTER TABLE memory_periods ADD COLUMN UNIQUE(kind,
key) ...`, which SQLite refuses to parse. The store then cannot open at all,
which is how it was found: six tests died on "near UNIQUE: syntax error".

A comment in the table that hit it helps the next reader of that file and
nobody else, so the rule is a test instead: walk every table in SCHEMA, ask
the migration reader what columns it sees, and require that each one is a real
column of that table - a bare identifier, declared in the table's own body,
and present in the table SQLite actually creates.
"""
import re
import sqlite3

import pytest

from solus import migrations
from solus.store import SCHEMA

_CONSTRAINT_WORDS = ("PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "CONSTRAINT")


def _declared_columns(body: str) -> set:
    """The real column names in a CREATE TABLE body: the first word of every
    line that is not a constraint."""
    out = set()
    for line in body.splitlines():
        ddl = line.split("--")[0].strip().rstrip(",").strip()
        if not ddl:
            continue
        first = ddl.split()[0]
        if first.upper() in _CONSTRAINT_WORDS or "(" in first:
            continue
        out.add(first)
    return out


def _tables(schema: str) -> dict:
    return {t: _declared_columns(b)
            for t, b in re.findall(
                r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\);", schema, re.S)}


def _problems(schema: str) -> list:
    """What the migration reader gets wrong about this schema, as strings."""
    declared = _tables(schema)
    bad = []
    for table, col, _ddl in migrations._schema_columns(schema):
        if not re.fullmatch(r"[A-Za-z_]\w*", col):
            bad.append(f"{table}: {col!r} is not an identifier")
        elif col not in declared.get(table, set()):
            bad.append(f"{table}: {col!r} is not declared in the table")
    return bad


def test_the_migration_reader_sees_only_real_columns_in_every_table():
    bad = _problems(SCHEMA)
    assert bad == [], (
        "the adoption pass would try to ADD these as columns and fail to "
        "parse; write a constraint as a separate CREATE INDEX instead: "
        + "; ".join(bad))


def test_every_column_it_sees_exists_in_the_table_sqlite_builds(tmp_path):
    """The other half: a column the reader invents must also be absent from
    the real table, so the two checks agree about the same fault."""
    db = sqlite3.connect(str(tmp_path / "s.db"))
    db.executescript(SCHEMA)
    for table, col, _ddl in migrations._schema_columns(SCHEMA):
        real = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        assert col in real, f"{table}.{col} is not a column of the real table"
    db.close()


def test_the_guard_catches_the_form_that_broke_the_store():
    """Pinned, so a future refactor cannot quietly neuter the two tests
    above: this is the exact shape that took the store down."""
    broken = """CREATE TABLE IF NOT EXISTS t (
  id INTEGER PRIMARY KEY,
  a TEXT NOT NULL,
  b TEXT NOT NULL,
  UNIQUE(a, b)
);
"""
    bad = _problems(broken)
    assert bad and "UNIQUE(a," in bad[0], bad
    # and the fixed form - a separate unique index - is clean
    fixed = """CREATE TABLE IF NOT EXISTS t (
  id INTEGER PRIMARY KEY,
  a TEXT NOT NULL,
  b TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_t ON t(a, b);
"""
    assert _problems(fixed) == []
