"""The memory index can be checked and re-derived.

memory_fts is external-content: it is derived from the memory table and the
two have to be kept in step by hand. Every writer does that, but nothing ever
CHECKED it and nothing could re-derive it - so a memory row whose index entry
went missing (a restored partial backup, a hand-fixed row, a writer that
forgets the mirror) would sit in the table and be unreachable by the query
that should find it, with no repair path.

Two things are pinned here, in this order: the check has to NOTICE the drift,
and a store opened on a drifted database has to repair it. FTS5 does both
itself - 'integrity-check' with the 1 argument compares the index against the
external content table, and 'rebuild' re-derives it - which is the pattern
the document index already uses (rebuild_document_fts / document_fts_intact
on solus/document-index).
"""

from solus.store import Store


def _drift(st):
    """A memory row the index never saw: the shape a partial restore or a
    forgotten mirror leaves behind."""
    cur = st.db.execute(
        "INSERT INTO memory(kind, status, text, ts, source, trust)"
        " VALUES ('fact', 'confirmed', 'the balcony plant needs water',"
        " 1, 'chat', 'owner')")
    st.db.commit()
    return cur.lastrowid


def test_the_check_notices_a_row_the_index_never_saw(tmp_path):
    st = Store(str(tmp_path))
    assert st.memory_fts_intact(), "a fresh store is intact"
    _drift(st)
    assert not st.memory_fts_intact(), "the drift was not noticed"
    # THE DRIFT IS STILL A DRIFT AND IT IS NO LONGER A SILENT ONE (#294).
    # This line used to assert that recall could NOT find the row - which was
    # the behaviour before the table fallback, and it was the defect: the fact
    # was saved and unreadable. Recall now asks the table when the index finds
    # nothing, so the drifted row IS found, and the check above is what still
    # says the index is out of step. The repair path below is unchanged.
    assert any("balcony" in ln for ln in st.recall("balcony", now=1e9)), (
        "the drift made a saved fact unreadable again")


def test_a_store_opened_on_drift_repairs_it(tmp_path):
    st = Store(str(tmp_path))
    _drift(st)
    assert not st.memory_fts_intact()
    st.db.close()
    st2 = Store(str(tmp_path))
    assert st2.memory_fts_intact(), "the index was not re-derived on boot"
    assert any("balcony" in ln
               for ln in st2.recall("balcony", now=1e9)), \
        "the repaired row is still unreachable"


def test_the_check_leaves_no_write_transaction_open(tmp_path):
    """The check is an INSERT, so it opens a write transaction. Left open,
    that holds the database's write lock for the life of the connection:
    the next writer on any other connection - a second Store, a worker
    subprocess, solus-ctl - waits busy_timeout and then fails "database is
    locked", and a wal_checkpoint cannot run either.

    Found by the two reds at cc06d04a (test_fixes.py:
    test_forget_in_chat_actually_deletes_and_dont_forget_does_not and
    test_summary_survives_restart_and_old_messages_pruned), both of which
    open a second app on the same data dir; measured there, the first
    Store's connection sat `in_transaction` after boot because the boot
    check had run on a database that had memory rows."""
    st = Store(str(tmp_path))
    st.remember("fact", "the balcony plant needs water", source="chat")
    st.db.close()
    st2 = Store(str(tmp_path))          # boot: rows exist, so the check runs
    assert not st2.db._raw.in_transaction, \
        "the boot check left a write transaction open"
    assert st2.document_fts_intact()
    assert not st2.db._raw.in_transaction, \
        "the document check left a write transaction open"
    # the consequence, measured rather than inferred: a second connection
    # writes without waiting out a busy timeout
    other = Store(str(tmp_path))
    other.db.execute("DELETE FROM session_trash WHERE deleted < 0")
    other.db.commit()
