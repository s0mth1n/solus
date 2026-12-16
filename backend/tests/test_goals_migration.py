"""The goals table gains full_tools without a duplicate-column throw.

12-17: Goals.__init__ ran a blind `ALTER TABLE goals ADD COLUMN full_tools`
two statements after the CREATE that already declares the column, so every
boot threw "duplicate column name: full_tools" into `except Exception: pass`.
The store counts a failed write before re-raising, so every clean boot traced
store_write_failed n=1 and then store_write_recovered, and because that trace
prints only at n==1 and n==3 a genuine first failure in the same window was
numbered 2 and never printed. These tests pin the three states that matter: a
fresh store, a store from before the column (the path a real upgrade takes),
and a real failure of that ALTER.
"""

import sqlite3

import pytest

from solus.goals import Goals
from solus.store import Store

# the goals table as a store written before full_tools existed has it
OLD_GOALS = """CREATE TABLE goals (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     text TEXT NOT NULL,
     status TEXT NOT NULL DEFAULT 'active',
     created REAL NOT NULL,
     updated REAL NOT NULL,
     steps_left INTEGER NOT NULL,
     secs_left REAL NOT NULL,
     task_id INTEGER,
     run_started REAL,
     note TEXT)"""


def goals_over(store, fails=None):
    """Construct Goals the way the agent does, recording failed writes."""
    if fails is not None:
        store.write_fail_hook = lambda exc, n: fails.append(
            (type(exc).__name__, str(exc), n))

    async def start_run(title, brief, max_steps=None, timeout=None,
                        full_tools=False):
        return 1

    def cancel_run(task_id):
        return True

    async def send(text):
        return None

    return Goals(store, start_run, cancel_run, send,
                 quiet_start=0, quiet_end=0)


def columns(store, table):
    return [r[1] for r in store.db.execute("PRAGMA table_info(%s)" % table)]


def test_a_fresh_store_does_not_throw_a_duplicate_column(tmp_path):
    st = Store(str(tmp_path))
    fails = []
    goals_over(st, fails)
    assert "full_tools" in columns(st, "goals")
    # no store_write_failed on a clean boot, so n=1 keeps meaning "first
    # real failure"
    assert fails == []
    assert int(getattr(st, "_write_fails", 0) or 0) == 0


def test_a_store_from_before_the_column_still_gains_it(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute(OLD_GOALS)
    st.db.execute(
        "INSERT INTO goals(text, status, created, updated, steps_left,"
        " secs_left) VALUES ('old goal','active',1.0,1.0,3,60.0)")
    st.db.commit()
    fails = []
    goals_over(st, fails)
    assert "full_tools" in columns(st, "goals")
    assert fails == []
    row = st.db.execute("SELECT text, full_tools FROM goals").fetchone()
    assert (row[0], row[1]) == ("old goal", 0)


class _AlterFails:
    """A raw connection whose ALTER on goals fails like a read-only file."""

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql, *args):
        if str(sql).lstrip().upper().startswith("ALTER TABLE GOALS"):
            raise sqlite3.OperationalError(
                "attempt to write a readonly database")
        return self._raw.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._raw, name)


def test_a_real_failure_is_counted_and_raised_not_swallowed(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute(OLD_GOALS)
    st.db.commit()
    st.db._raw = _AlterFails(st.db._raw)
    fails = []
    with pytest.raises(sqlite3.OperationalError) as caught:
        goals_over(st, fails)
    assert "readonly" in str(caught.value)
    # counted as the first failure and raised, not dropped on the floor.
    # add_missing_columns retries once with a DEFAULT clause, so the same
    # error is counted twice before it propagates; the line that matters is
    # the first one, numbered 1, which is the n the trace prints.
    assert fails[0] == ("OperationalError",
                        "attempt to write a readonly database", 1)
    assert [n for _e, _m, n in fails] == [1, 2]
    # and the store really is still missing the column, so nothing pretends
    # the upgrade happened
    assert "full_tools" not in columns(st, "goals")
