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
    assert not any("balcony" in ln for ln in st.recall("balcony", now=1e9))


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
