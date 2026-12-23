"""Taking one entry out of the vault index costs the same at any size (12-19).

vault_fts is an FTS5 table, and FTS5 has no index on its ordinary columns:
`DELETE FROM vault_fts WHERE source=? AND ref=?` reads every row of the
index, text included, to find the one it wants. That delete runs on every
add_message (vault_fts_add re-indexes by deleting first), every memory write
and every drop, so each message written cost a pass over the whole index
(measured on this box: 3.8 ms a message at 5,000 indexed rows, 10.7 ms at
20,000, linear, with the store's one lock held throughout). /compress and a
session resume delete once per message in a loop, which made them quadratic.

The fix asks the full-text index for the candidates (a phrase match on the
ref column) and keeps the exact equality on both columns, so the answer is
the same row and the cost no longer moves with the size of the index.

The cost is counted in SQLite VM steps through the progress handler, not
in wall time, so the test is the same on a loaded CI box and a quiet one.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.store import Store  # noqa: E402


def _fill(store, n):
    """n indexed messages, written directly so the setup itself is cheap."""
    now = time.time()
    store.db.executemany(
        "INSERT INTO messages(session, role, content, ts) VALUES (?,?,?,?)",
        [("chat", "user", f"filler line {i} about the delhi trip and tea",
          now) for i in range(n)])
    store.db.commit()
    store.rebuild_vault_fts()


def _steps(store, fn):
    """VM steps fn makes on the store's connection."""
    n = [0]

    def tick():
        n[0] += 1
        return 0

    raw = store.db._raw
    raw.set_progress_handler(tick, 50)
    try:
        fn()
    finally:
        raw.set_progress_handler(None, 0)
    return n[0]


def _store(tmp_path, name, n):
    st = Store(str(tmp_path / name))
    _fill(st, n)
    return st


def test_unindexing_one_entry_does_not_read_the_whole_index(tmp_path):
    small = _store(tmp_path, "small", 100)
    big = _store(tmp_path, "big", 4000)
    s = _steps(small, lambda: small.vault_fts_del("message", "50"))
    b = _steps(big, lambda: big.vault_fts_del("message", "50"))
    # forty times the rows: a scan is ~40x the steps, an index lookup is not
    assert b < 3 * max(s, 1), (s, b)


def test_writing_a_message_does_not_read_the_whole_index(tmp_path):
    small = _store(tmp_path, "small", 100)
    big = _store(tmp_path, "big", 4000)
    s = _steps(small, lambda: small.add_message("chat", "user", "hello pune"))
    b = _steps(big, lambda: big.add_message("chat", "user", "hello pune"))
    assert b < 3 * max(s, 1), (s, b)


def test_compress_is_not_quadratic_in_the_chat_length(tmp_path):
    """replace_history unindexes every old row: 40x the rows must be about
    40x the work, not 1600x."""
    small = _store(tmp_path, "small", 100)
    big = _store(tmp_path, "big", 4000)
    msgs = [{"role": "assistant", "content": "summary of what came before"}]
    s = _steps(small, lambda: small.replace_history("chat", msgs))
    b = _steps(big, lambda: big.replace_history("chat", msgs))
    assert b < 40 * 4 * max(s, 1), (s, b)
    assert big.vault_fts_intact()


def test_the_lookup_still_removes_exactly_the_named_entry(tmp_path):
    st = Store(str(tmp_path / "d"))
    for source, ref in (("message", "301"), ("memory", "301"),
                        ("message", "3011"), ("page", "people/ravi"),
                        ("page", "people/ravi-kumar"),
                        ("page", 'odd "quoted" ref'), ("page", "_"),
                        ("page", "/")):
        st.vault_fts_add(source, ref, f"text for {source} {ref}")

    def have():
        return sorted(tuple(r) for r in st.db.execute(
            "SELECT source, ref FROM vault_fts").fetchall())

    st.vault_fts_del("message", "301")
    assert ("message", "301") not in have()
    assert ("memory", "301") in have() and ("message", "3011") in have()
    st.vault_fts_del("page", "people/ravi")
    assert ("page", "people/ravi") not in have()
    assert ("page", "people/ravi-kumar") in have()
    st.vault_fts_del("page", 'odd "quoted" ref')
    assert ("page", 'odd "quoted" ref') not in have()
    # a ref with no word in it has no token to match: it is still removed
    st.vault_fts_del("page", "_")
    st.vault_fts_del("page", "/")
    assert ("page", "_") not in have() and ("page", "/") not in have()
    # re-indexing replaces, it does not duplicate
    st.vault_fts_add("memory", "301", "new text")
    assert have().count(("memory", "301")) == 1
    assert st.db.execute(
        "SELECT text FROM vault_fts WHERE source='memory' AND ref='301'"
    ).fetchone()[0] == "new text"


def test_drop_message_takes_its_index_entry(tmp_path):
    st = Store(str(tmp_path / "d"))
    rid = st.add_message("chat", "user", "a line about the dentist")
    st.add_message("chat", "user", "another line")
    assert st.drop_message(rid)
    refs = [r[0] for r in st.db.execute(
        "SELECT ref FROM vault_fts WHERE source='message'").fetchall()]
    assert str(rid) not in refs and len(refs) == 1
