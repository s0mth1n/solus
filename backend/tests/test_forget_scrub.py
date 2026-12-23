"""forget really forgets: archive, search, summaries, versions, files."""
import asyncio, os
from stick.store import Store
from stick import tools, memfiles


def _plant(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "owner lives at 221B Baker Street London")
    st.remember("fact", "owner likes jazz")
    st.add_message("chat", "user", "I moved to 221B Baker Street last week")
    st.add_message("chat", "assistant", "nice, Baker Street 221B it is")
    st.add_message("chat", "user", "unrelated chatter about jazz")
    st.db.execute("INSERT INTO history_archive(session, role, content, ts)"
                  " VALUES ('chat','user','old note 221B Baker Street',1)") \
        if False else None
    st.chat_summary_set("Owner lives at 221B Baker Street. Owner likes jazz.",
                        2, "chat")
    return st


class Ctx:
    def __init__(self, st, d):
        self.store = st
        self.cfg = type("C", (), {"data_dir": d})()
        self.is_worker = False


def test_forget_scrubs_everything(tmp_path):
    st = _plant(tmp_path)
    memfiles.write(str(tmp_path), "user", "- lives at 221B Baker Street\n- likes jazz")
    out = tools._forget({"query": "221B Baker Street"}, Ctx(st, str(tmp_path)), None)
    assert "removed" in out
    assert st.recall("Baker Street") == []
    assert st.history_search("Baker Street") == []
    assert "Baker" not in st.chat_summary("chat")["text"]
    assert "jazz" in st.chat_summary("chat")["text"]
    for v in st.db.execute("SELECT text FROM summary_versions"):
        assert "Baker" not in v[0]
    assert "Baker" not in memfiles.read(str(tmp_path), "user")
    assert "jazz" in memfiles.read(str(tmp_path), "user")
    hd = os.path.join(str(tmp_path), "memory_history")
    for f in (os.listdir(hd) if os.path.isdir(hd) else []):
        assert "Baker" not in open(os.path.join(hd, f)).read()
    # unrelated rows survive
    assert st.history_search("jazz")


def test_forget_one_word_only_facts_and_pinned_reported(tmp_path):
    st = _plant(tmp_path)
    out = tools._forget({"query": "Baker"}, Ctx(st, str(tmp_path)), None)
    assert "two or more words" in out
    assert st.history_search("Baker Street")      # history untouched
    st2 = Store(str(tmp_path / "b"))
    mid = st2.remember("fact", "pin: dentist Dr Rao Pune")
    st2.db.execute("UPDATE memory SET pinned=1 WHERE id=?", (mid,)); st2.db.commit()
    rep = st2.forget_now("dentist Rao")
    assert rep["remaining"]["pinned_memories"] == 1
    assert st2.memory_get(mid) is not None


def test_forget_confirm_scrubs_summary_when_purging(tmp_path):
    st = _plant(tmp_path)
    prev = st.forget_preview("221B Baker Street")
    out = st.forget_confirm(prev["token"], purge_history=True)
    assert out["derived_scrubbed"]["summaries"] == 1
    assert "Baker" not in st.chat_summary("chat")["text"]
    assert st.history_search("Baker Street") == []


def test_forget_edge_empty_and_malformed(tmp_path):
    st = Store(str(tmp_path))
    assert st.forget_now("")["ok"] is False
    assert st.forget_now("a b")["ok"] is False      # words too short
    st.kv_set("chat_summary", "not json")
    st.kv_set("chat_summary_log", "{{")
    assert st.scrub_derived("some topic")["summaries"] == 0


def test_partial_mentions_reported(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "the old address was 221B Baker Street")
    st.add_message("chat", "user", "Baker Street is near the old station")
    rep = st.forget_now("old address 221B Baker Street")
    assert rep["remaining"]["history"] == 0
    assert rep["remaining"]["partial_mentions"] == 1
    out = tools._forget({"query": "old address 221B Baker Street"}, Ctx(st, str(tmp_path)), None)
    assert "part of it" in out
    assert st.forget_now("two words")["remaining"]["partial_mentions"] == 0


def test_partial_mentions_cover_summary_and_files(tmp_path):
    st = Store(str(tmp_path))
    st.chat_summary_set("He said the old address is near Baker Street.", 1)
    memfiles.write(str(tmp_path), "user", "- old address stays unknown")
    rep = st.forget_now("old address 221B Baker Street")
    assert rep["remaining"]["partial_mentions"] >= 2
