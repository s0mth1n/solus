"""A FACT KEEPS THE CHAT IT WAS SAID IN, AND ANOTHER CHAT CAN RECALL IT.

The row: memory was per-conversation. What he told Stick on Monday has to be
there on Friday, in a different thread, and the answer has to say which chat
it came from - a fact from another conversation that reads as if it was said
in this one is a wrong attribution, and that is worse than no memory.

Store level only: the row carries the chat and his own words, the answer
names the chat when it is not the one asking, and a row with no chat (an
older row, a summary, a worker note) says nothing rather than guessing.
"""
import sqlite3
import tempfile

from stick.store import SCHEMA, Store


def _store():
    return Store(tempfile.mkdtemp())


def _rows(st):
    return [dict(r) for r in st.db.execute(
        "SELECT id, text, chat_id, words, ts FROM memory "
        "WHERE superseded_by IS NULL ORDER BY id").fetchall()]


# ---- the row carries its provenance -------------------------------------

def test_a_fact_keeps_the_chat_it_was_said_in_and_his_words():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111",
                words="the rent is due on friday")
    rows = _rows(st)
    assert len(rows) == 1, rows
    assert rows[0]["chat_id"] == "tg:111", rows
    assert rows[0]["words"] == "the rent is due on friday", rows
    assert rows[0]["ts"], rows


def test_memory_provenance_gives_each_row_its_chat_and_date():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111")
    got = st.memory_provenance(["the rent is due on friday"])
    assert got["the rent is due on friday"]["chat"] == "tg:111", got
    assert got["the rent is due on friday"]["ts"], got


# ---- a different chat recalls it, and says where it came from -----------

def test_a_fact_survives_into_a_different_chat_and_says_which_chat():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111")
    elsewhere = st.recall("rent due", now=1e9, chat_id="app")
    assert len(elsewhere) == 1, elsewhere
    assert "rent is due" in elsewhere[0], elsewhere
    assert "your Telegram chat" in elsewhere[0], elsewhere
    # the chat it was said in needs no attribution: a fact said here is not
    # "from" anywhere
    here = st.recall("rent due", now=1e9, chat_id="tg:111")
    assert len(here) == 1, here
    assert "your Telegram chat" not in here[0], here


def test_a_row_with_no_chat_is_never_attributed_to_one():
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner")
    served = st.recall("rent due", now=1e9, chat_id="app")
    assert len(served) == 1, served
    assert "your Telegram chat" not in served[0], served
    assert "said in" not in served[0], served


# ---- the interaction with a superseded value ---------------------------

def test_a_correction_from_another_chat_beats_the_older_value():
    """The two rows are one subject, so the correction wins even though it
    was said somewhere else, and the answer says both which value he holds
    now and that it replaced the other one. Attribution must never cost the
    correction its place: a newer value from a different chat is still the
    value he holds."""
    st = _store()
    st.remember("fact", "the gate code is 4417", source="chat",
                trust="owner", chat_id="tg:111")
    st.remember("fact", "the gate code is 4418", source="chat",
                trust="owner", chat_id="app")
    for asked in ("tg:111", "app", None):
        served = st.recall("gate code", now=1e9, chat_id=asked)
        assert len(served) == 1, (asked, served)
        assert "4418" in served[0], (asked, served)
        assert "this replaced the other value" in served[0], (asked, served)


# ---- an existing store, not a fresh one --------------------------------
#
# Every test above builds a new Store, which is exactly why the gate found
# what they missed: a new database gets the columns from the schema text, and
# a database that already exists does not - the schema is only read when the
# table is created. On a real store at version 3 the columns never arrived,
# memory_list and memory_get raised "no such column: m.chat_id", and the
# attribution quietly did nothing. This test builds the store the build
# before this branch left behind.

BEFORE_THIS_BRANCH = """
CREATE TABLE memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed', text TEXT NOT NULL,
  ts REAL NOT NULL, source TEXT, trust TEXT, source_message_id INTEGER,
  superseded_by INTEGER, valid_to REAL, turn_seq INTEGER,
  last_used REAL, pinned INTEGER NOT NULL DEFAULT 0);
"""


def _store_from_before(tmp_path):
    """A store at schema version 3 whose memory table has neither column."""
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    path = data / "solus.db"
    con = sqlite3.connect(str(path))
    con.executescript(BEFORE_THIS_BRANCH)
    con.execute("INSERT INTO memory(kind, text, ts, source, trust) VALUES "
                "('fact', 'he likes tea', 1.0, 'chat', 'owner')")
    con.execute("PRAGMA user_version=3")
    con.commit()
    con.close()
    return str(data)


def test_an_existing_store_gains_the_chat_columns(tmp_path, monkeypatch):
    """THE MIGRATION IS WHAT THIS PROVES, and on its own it did not.

    Opening a store also adopts every column the schema declares that a
    stored table lacks, so these two columns arrived with or without the
    migration and this test passed with migration 4 taken out of the list.
    Adoption is switched off for this test, which leaves the migration as the
    only thing that can bring the columns - and the version number is
    asserted too, because the version is what adoption never touches and the
    migration always does."""
    from stick import migrations as _M
    monkeypatch.setattr(_M, "add_missing_columns", lambda *a, **k: [])
    st = Store(_store_from_before(tmp_path))
    try:
        # THE SCHEMA HAS MOVED PAST 4 (12-18): what this pins is that the chat
        # migration ran, not that nothing ran after it - pinning the exact
        # number redded this file on main the moment the next migration landed.
        assert _M.version(st.db) >= 4, _M.version(st.db)
        cols = {r[1] for r in st.db.execute("PRAGMA table_info(memory)")}
        assert "chat_id" in cols and "words" in cols, cols
        # the two tools that read every column work on the old rows
        rows = st.memory_list()
        assert rows and "chat_id" in rows[0], rows
        assert st.memory_get(rows[0]["id"])["chat_id"] is None
        # and a fact written now carries its chat, which the answer names
        st.remember("fact", "the rent is due on friday", source="chat",
                    trust="owner", chat_id="tg:111")
        served = st.recall("rent due", now=1e9, chat_id="app")
        assert "your Telegram chat" in served[0], served
    finally:
        st.close()


def test_adoption_has_nothing_left_to_do_once_the_migration_has_run(tmp_path):
    """The other half, with adoption left on: the migration runs first and
    moves the version, so adoption finds nothing missing. A store that only
    looked right because adoption covered for a missing migration would show
    these columns in adoption's list instead."""
    from stick import migrations as _M
    data = _store_from_before(tmp_path)
    st = Store(data)
    try:
        # THE SCHEMA HAS MOVED PAST 4 (12-18): what this pins is that the chat
        # migration ran, not that nothing ran after it - pinning the exact
        # number redded this file on main the moment the next migration landed.
        assert _M.version(st.db) >= 4, _M.version(st.db)
        cols = {r[1] for r in st.db.execute("PRAGMA table_info(memory)")}
        assert {"chat_id", "words"} <= cols, cols
        added = _M.add_missing_columns(st.db, SCHEMA)
        assert not [c for c in added if c.startswith("memory.")], added
    finally:
        st.close()


# ---- attribution is not a tiebreaker -----------------------------------

def test_the_asking_chat_does_not_change_the_order():
    """Two unrelated facts, one per chat, come back in the same order
    whichever chat asks. The chat a fact was said in says where it came
    from; it must not make that fact rank higher for the chat asking."""
    st = _store()
    st.remember("fact", "the rent is due on friday", source="chat",
                trust="owner", chat_id="tg:111")
    st.remember("fact", "the boiler is serviced in may", source="chat",
                trust="owner", chat_id="app")

    def order(asked):
        return [x.split(" [")[0]
                for x in st.recall("rent boiler", now=1e9, chat_id=asked)]

    here, there = order("tg:111"), order("app")
    assert len(here) == 2, here
    assert here == there, (here, there)
