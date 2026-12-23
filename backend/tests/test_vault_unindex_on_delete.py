"""A message or fact that is deleted leaves the vault index with it (12-19).

vault_fts is derived from messages and memory, and add_message, /compress
and a resume keep it in step by hand. Most of the paths that delete rows did
not: the budget's 30-day/5000-row cut, its memory compaction, clear_session,
the app's "clear", a side thread's delete and group_forget_all all removed
rows and left their index entries behind. Three things followed:

- the index grew without bound for as long as the process ran (messages are
  held to 5000 rows; their index entries were not), and every index write
  pays for its size;
- orphans take search slots: vault_fts_search answers its top 12, and old
  hits for a word crowd out the one live message that has it;
- the next boot found the counts disagreeing and rebuilt the whole index,
  and "forget everything from this group" left the group's words on disk in
  the index until then.

The store now removes the entry when the row goes, with a trigger, so every
deleting path is covered, including the ones in agent.py and budget.py.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import budget  # noqa: E402
from stick.store import Store  # noqa: E402


def _refs(st, source):
    return {r[0] for r in st.db.execute(
        "SELECT ref FROM vault_fts WHERE source=?", (source,)).fetchall()}


def test_the_budget_cut_takes_the_pruned_messages_out_of_the_index(tmp_path):
    st = Store(str(tmp_path / "d"))
    old = [st.add_message("chat", "user", f"zebra crossing note {i}")
           for i in range(20)]
    st.db.execute("UPDATE messages SET ts=? WHERE id IN (%s)"
                  % ",".join("?" * len(old)), [time.time() - 90 * 86400] + old)
    st.db.commit()
    live = st.add_message("chat", "user", "the zebra at the zoo")
    budget.enforce(st, str(tmp_path / "d"))
    assert not ({str(i) for i in old} & _refs(st, "message"))
    assert st.vault_fts_intact()
    # the one live line is what a search for the word finds, not 12 orphans
    hits = [h["ref"] for h in st.vault_fts_search("zebra", 12)
            if h["source"] == "message"]
    assert hits == [str(live)]


def test_memory_compaction_takes_the_compacted_facts_out(tmp_path,
                                                        monkeypatch):
    st = Store(str(tmp_path / "d"))
    ids = [st.remember("fact", f"owner fact number {i} about kiwis")
           for i in range(8)]
    ids = [i for i in ids if i]
    assert len(ids) >= 6
    monkeypatch.setattr(budget, "MAX_MEMORY_ROWS", 3)
    budget.enforce(st, str(tmp_path / "d"))
    left = {str(r[0]) for r in st.db.execute("SELECT id FROM memory")}
    assert _refs(st, "memory") <= left
    assert st.vault_fts_intact()


def test_clearing_a_chat_clears_its_index_entries(tmp_path):
    st = Store(str(tmp_path / "d"))
    ids = [st.add_message("chat", "user", f"line {i}") for i in range(5)]
    st.clear_session("chat")
    assert not ({str(i) for i in ids} & _refs(st, "message"))
    assert st.vault_fts_intact()


def test_forgetting_a_group_leaves_none_of_its_words_in_the_index(tmp_path):
    st = Store(str(tmp_path / "d"))
    st.add_message("group:42", "user", "the secret plan is pomegranate")
    st.add_message("chat", "user", "my own line")
    st.group_forget_all(42)
    words = " ".join(r[0] for r in st.db.execute(
        "SELECT text FROM vault_fts").fetchall())
    assert "pomegranate" not in words
    assert "my own line" in words


def test_a_moved_row_keeps_its_entry(tmp_path):
    """/compress and a resume delete rows and write their replacements,
    indexing them by hand. The trigger fires on the delete, before the new
    rows arrive, so what is written afterwards stays indexed."""
    st = Store(str(tmp_path / "d"))
    for i in range(4):
        st.add_message("chat", "user", f"before {i}")
    st.replace_history("chat", [{"role": "assistant",
                                 "content": "summary of the gooseberry talk"}])
    rid = st.db.execute("SELECT id FROM messages").fetchone()[0]
    assert _refs(st, "message") == {str(rid)}
    assert st.vault_fts_intact()
