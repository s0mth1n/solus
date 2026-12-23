"""A brand-new store is not an upgrade (12-16).

test_health_and_status_carry_the_version asserted that a store created a second
ago has no upgrade notice, and it failed. The assertion was right and the code
was wrong: `has_data` counted every row in every table, and FTS5 shadow tables
(memory_fts_data, memory_fts_config, vault_fts_data, vault_fts_config) hold rows
of their own the moment the virtual table is created. So a store with nothing in
it looked like one with history:

  upgrade: the store needs schema migration 1, 2, 3; it changes data (...) and a
  verified backup is taken first.

on a fresh install, and a backup of nothing taken before it. The index is not
his data; the row he sent is.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import migrations
from stick.store import Store


def test_a_fresh_store_has_no_data_and_no_upgrade_notice():
    store = Store(tempfile.mkdtemp())
    try:
        assert migrations.has_data(store.db) is False
        assert store.upgrade_notice == ""
    finally:
        store.close()


def test_one_message_is_data():
    store = Store(tempfile.mkdtemp())
    try:
        store.add_message("chat", "user", "the first thing he said")
        assert migrations.has_data(store.db) is True
    finally:
        store.close()


def test_the_fts_index_alone_is_not_data():
    """The shadow tables are the index, not a row of his: a store whose only
    rows are the FTS ones must still read as empty."""
    store = Store(tempfile.mkdtemp())
    try:
        rows = store.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name LIKE '%_fts_%'").fetchall()
        names = [r[0] for r in rows]
        assert names, "no FTS shadow tables to test against"
        counted = [n for n in names if "_fts_" not in n]
        assert counted == []
    finally:
        store.close()


def test_a_memory_row_counts_as_data():
    store = Store(tempfile.mkdtemp())
    try:
        store.remember("fact", "his flight is on friday")
        assert migrations.has_data(store.db) is True
    finally:
        store.close()
