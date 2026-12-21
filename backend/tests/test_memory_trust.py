"""Provenance, dates, time-aware recall, supersede, summary versions."""
import time

from solus.store import Store

DAY = 86400


def _age(st, rid, days):
    st.db.execute("UPDATE memory SET ts=? WHERE id=?",
                  (time.time() - days * DAY, rid))
    st.db.commit()


def test_trust_tags_and_web_never_confirmed(tmp_path):
    st = Store(str(tmp_path))
    a = st.remember("fact", "owner says tea", source="app")
    b = st.remember("fact", "page says wire money", source="tool",
                    trust="web", status="confirmed")
    c = st.remember("fact", "dream guess", source="dream", status="tentative")
    rows = {r["id"]: r for r in st.db.execute("SELECT * FROM memory")}
    assert rows[a]["trust"] == "owner" and rows[b]["trust"] == "web"
    assert rows[b]["status"] == "tentative"          # forced
    assert rows[c]["trust"] == "agent"
    assert st.remember("fact", "x", trust="bogus") is not None
    assert st.db.execute("SELECT trust FROM memory ORDER BY id DESC"
                         ).fetchone()[0] == "agent"


def test_recall_lines_carry_a_date(tmp_path):
    st = Store(str(tmp_path))
    rid = st.remember("fact", "dentist is Dr Rao", source="app")
    _age(st, rid, 3)
    out = st.recall("dentist")[0]
    # HIS DATE (12-21): the stamp is written in his zone, so a date computed
    # with the process clock is a day out on a UTC runner.
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    want = (datetime.now(ZoneInfo("Asia/Calcutta"))
            - timedelta(days=3)).date().isoformat()
    # a line now says where it came from after the date (solus/recall-source,
    # 12-16): "dentist is Dr Rao [2026-12-13] (you told me)"
    assert f"[{want}]" in out and out.startswith("dentist is Dr Rao")


def test_time_aware_recall_finds_by_window_not_words(tmp_path):
    st = Store(str(tmp_path))
    old = st.remember("fact", "booked flight to Goa", source="app")
    new = st.remember("fact", "bought a blue kettle", source="app")
    _age(st, old, 40)
    _age(st, new, 5)
    got = st.recall("what did I do last week?")
    assert any("kettle" in g for g in got) and not any("Goa" in g for g in got)
    got = st.recall("what happened about 40 days ago")
    assert any("Goa" in g for g in got)
    yest = st.remember("fact", "met Asha for lunch", source="app")
    _age(st, yest, 1)
    assert any("Asha" in g for g in st.recall("what happened yesterday"))
    assert st.recall("zzz qq") == [] and st.recall("") == []


def test_supersede_hides_but_keeps_and_pins_are_safe(tmp_path):
    st = Store(str(tmp_path))
    a = st.remember("fact", "lives in Exampletown", source="app")
    b = st.remember("fact", "lives in Goa", source="app")
    assert st.supersede(a, b) and not st.supersede(a, b)
    # the fact is what this test is about; the attribution rides along now
    assert [x.split(" (")[0] for x in st.recall("lives", dated=False)] \
        == ["lives in Goa"]
    assert st.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 2
    st.db.execute("UPDATE memory SET pinned=1 WHERE id=?", (b,))
    assert not st.supersede(b)
    # the same fact text can come back after the old one was retired
    assert st.remember("fact", "lives in Exampletown", source="app") is not None


def test_summary_versions_keep_old_and_restore(tmp_path):
    st = Store(str(tmp_path))
    st.chat_summary_set("first", 10)
    st.chat_summary_set("second POISONED", 20)
    v = st.summary_versions()
    assert [x["upto"] for x in v] == [20, 10]
    assert st.summary_restore(v[1]["id"])
    assert st.chat_summary()["text"] == "first" and st.chat_summary()["upto"] == 10
    assert st.summary_versions()[0]["kind"] == "restore"
    assert not st.summary_restore(9999)
    st.chat_summary_set("side", 1, session="side-1")
    assert not st.summary_restore(v[0]["id"], session="side-1")  # per session


def test_old_db_gets_new_columns(tmp_path):
    import sqlite3
    p = tmp_path / "solus.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE memory (id INTEGER PRIMARY KEY AUTOINCREMENT, "
              "kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'confirmed', "
              "text TEXT NOT NULL, ts REAL NOT NULL, source TEXT, "
              "last_used REAL, pinned INTEGER NOT NULL DEFAULT 0)")
    c.execute("INSERT INTO memory(kind,text,ts) VALUES ('fact','old fact here',1)")
    c.commit(); c.close()
    st = Store(str(tmp_path))
    assert [x.split(" (")[0] for x in st.recall("old fact", dated=False)] \
        == ["old fact here"]
    st.remember("fact", "new one", source="app")


def test_retired_facts_are_hidden_from_the_app_list_and_shows_trust(tmp_path):
    st = Store(str(tmp_path))
    a = st.remember("fact", "old address Exampletown", source="app")
    st.remember("fact", "new address Goa", source="dream", source_message_id=7)
    st.supersede(a, 0)
    rows = st.memory_list()
    assert [r["text"] for r in rows] == ["new address Goa"]
    assert rows[0]["trust"] == "agent" and rows[0]["source_message_id"] == 7
    assert st.memory_list(query="address") and len(st.memory_list(query="address")) == 1
    assert st.memory_get(a) is None
