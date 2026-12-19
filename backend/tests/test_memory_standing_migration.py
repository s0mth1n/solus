"""A STORE BUILT BEFORE THE COLUMN GETS IT, AND ITS OLD ROWS STILL READ.

memory.standing went into SCHEMA on 12-19 with no numbered migration, on the
argument that the adoption pass that runs on every open would carry it to a
store that already exists. That argument holds only where adoption runs, and
the schema text reaches no store that has ever been opened before.

So this file builds the store the build before the column actually left
behind - the real memory table from ac553206, at the version that build
wrote, with rows in it - and opens it with this build. The migration is the
only thing under test: adoption is switched off in the two tests where its
answer would hide the migration's, and the last test cuts the migration out
to show the column then does not arrive.
"""
import sqlite3

import pytest

from solus import migrations as M
from solus.store import Store

# the memory table exactly as ac553206 (the build before the column) wrote it
BEFORE_THE_COLUMN = """
CREATE TABLE memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed',
  text TEXT NOT NULL,
  ts REAL NOT NULL,
  source TEXT,
  last_used REAL,
  pinned INTEGER NOT NULL DEFAULT 0,
  trust TEXT,
  source_message_id INTEGER,
  chat_id TEXT,
  words TEXT,
  superseded_by INTEGER,
  valid_to REAL,
  turn_seq INTEGER);
"""


def _store_before(tmp_path, facts=("he likes tea",)):
    """A real store at version 5 whose memory table predates the column."""
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    path = data / "solus.db"
    con = sqlite3.connect(str(path))
    con.executescript(BEFORE_THE_COLUMN)
    for i, text in enumerate(facts):
        con.execute("INSERT INTO memory(kind, text, ts, source, trust) "
                    "VALUES ('fact', ?, ?, 'chat', 'owner')",
                    (text, 1.0 + i))
    con.execute("PRAGMA user_version=5")     # what that build stamped
    con.commit()
    con.close()
    return str(data)


def _columns(st):
    return {r[1] for r in st.db.execute("PRAGMA table_info(memory)")}


def test_a_store_from_before_the_column_gains_it_and_its_rows_default_to_0(
        tmp_path):
    data = _store_before(tmp_path)
    st = Store(data)
    try:
        assert M.version(st.db) == M.CURRENT
        assert 6 in [a["version"] for a in st.migration["applied"]], \
            st.migration
        assert "standing" in _columns(st), _columns(st)
        # an old fact was never flagged: 0, not NULL, so every reader of the
        # flag can compare it without a null branch
        assert st.db.execute(
            "SELECT standing FROM memory").fetchone()[0] == 0
        # the tools that read every column work on the old rows
        assert st.memory_list()
    finally:
        st.close()


def test_the_migration_brings_it_and_adoption_is_not_needed(tmp_path,
                                                            monkeypatch):
    """THE PREMISE THE OTHER TEST FILE PINS. Adoption is switched off here
    for the same reason test_memory_across_chats switches it off: with it on,
    a missing migration is covered by a pass that runs anyway, and the test
    proves nothing about the migration. With it off, the migration is the
    only thing that can bring the column."""
    monkeypatch.setattr(M, "add_missing_columns", lambda *a, **k: [])
    data = _store_before(tmp_path)
    st = Store(data)
    try:
        assert "standing" in _columns(st), _columns(st)
        assert M.version(st.db) == M.CURRENT
    finally:
        st.close()


def test_without_the_migration_the_store_cannot_open_with_adoption_off(
        tmp_path, monkeypatch):
    """What the red said, kept as a test so the column cannot quietly go back
    to being a line of SCHEMA and nothing else: cut migration 6 out, leave
    adoption off, and the same store fails to open naming the column."""
    monkeypatch.setattr(M, "add_missing_columns", lambda *a, **k: [])
    monkeypatch.setattr(M, "MIGRATIONS",
                        [m for m in M.MIGRATIONS if m.version != 6])
    monkeypatch.setattr(M, "CURRENT", 5)
    data = _store_before(tmp_path)
    with pytest.raises(M.SchemaError) as ei:
        Store(data)
    assert "memory.standing" in str(ei.value), str(ei.value)


def test_a_debt_written_after_the_upgrade_is_standing_and_a_dated_plan_is_not(
        tmp_path):
    """The column is not decoration: on the upgraded store the detector still
    tells a balance from an arrangement, and the old rows stay unflagged."""
    data = _store_before(tmp_path)
    st = Store(data)
    try:
        st.remember("fact", "I owe sam 500 rupees", source="chat",
                    trust="owner")
        st.remember("fact", "the dentist is on Sunday 20 Dec 2026",
                    source="chat", trust="owner")
        got = {r["text"]: r["standing"] for r in st.db.execute(
            "SELECT text, standing FROM memory")}
        assert got["I owe sam 500 rupees"] == 1, got
        assert got["the dentist is on Sunday 20 Dec 2026"] == 0, got
        assert got["he likes tea"] == 0, got
    finally:
        st.close()
