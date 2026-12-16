"""add_missing_columns retries only the one case it exists for.

12-17: it caught every OperationalError from its ALTER and retried with
DEFAULT '', so a locked, read-only or corrupt store was tried twice. The store
counts each failed write, so one real failure arrived as n=1 then n=2 (the
user-facing line fires at n==3), and the second attempt's message could
replace the first one's, so the error he would read was the wrong one. These
tests pin the three shapes: one attempt and one count for a real failure, the
retry kept for a NOT NULL column with no default, and the first message kept
when both attempts fail.
"""

import sqlite3

import pytest

from solus import migrations
from solus.store import Store

OLD = """CREATE TABLE IF NOT EXISTS things (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     note TEXT);"""

WITH_DEFAULT = """CREATE TABLE IF NOT EXISTS things (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     note TEXT,
     flag INTEGER NOT NULL DEFAULT 0);"""

NO_DEFAULT = """CREATE TABLE IF NOT EXISTS things (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     note TEXT,
     flag TEXT NOT NULL);"""


class _AltersFail:
    """A raw connection whose ALTER on things fails with the given messages."""

    def __init__(self, raw, messages):
        self._raw = raw
        self._messages = list(messages)
        self.alters = 0

    def execute(self, sql, *args):
        if str(sql).lstrip().upper().startswith("ALTER TABLE THINGS"):
            self.alters += 1
            raise sqlite3.OperationalError(self._messages.pop(0))
        return self._raw.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._raw, name)


def test_a_real_failure_is_tried_once_and_counted_once(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute(OLD)
    st.db.commit()
    fails = []
    st.write_fail_hook = lambda exc, n: fails.append((str(exc), n))
    raw = _AltersFail(st.db._raw, ["attempt to write a readonly database"])
    st.db._raw = raw
    with pytest.raises(sqlite3.OperationalError) as caught:
        migrations.add_missing_columns(st.db, WITH_DEFAULT)
    assert str(caught.value) == "attempt to write a readonly database"
    assert raw.alters == 1              # no pointless second attempt
    assert fails == [("attempt to write a readonly database", 1)]


def test_a_not_null_column_with_no_default_still_gets_its_retry(tmp_path):
    db = sqlite3.connect(str(tmp_path / "t.db"))
    db.execute("CREATE TABLE things (id INTEGER PRIMARY KEY, note TEXT)")
    db.execute("INSERT INTO things(note) VALUES ('x')")
    added = migrations.add_missing_columns(db, NO_DEFAULT)
    assert added == ["things.flag"]
    assert db.execute("SELECT flag FROM things").fetchone()[0] == ""


def test_the_second_attempt_never_replaces_the_first_message(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute(OLD)
    st.db.commit()
    traced = []
    st._log_line = lambda event, **kw: traced.append((event, kw))
    raw = _AltersFail(st.db._raw, [
        "Cannot add a NOT NULL column with default value NULL",
        "disk I/O error"])
    st.db._raw = raw
    with pytest.raises(sqlite3.OperationalError) as caught:
        migrations.add_missing_columns(st.db, NO_DEFAULT)
    assert str(caught.value) == (
        "Cannot add a NOT NULL column with default value NULL")
    assert raw.alters == 2
    # the retry is on its own line, so the two attempts are told apart
    assert [e for e, _kw in traced] == ["schema_alter_retried"]
    assert traced[0][1]["column"] == "flag"
