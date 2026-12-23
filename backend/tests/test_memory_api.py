"""Memory UI API: list/search with provenance, edit, pin, delete,
markdown export, and forget-about-X with a preview-then-confirm token."""

import json
import time

from stick.store import Store
from test_appapi import make, req, run


def _seed(st):
    st.remember("fact", "Tester takes his coffee black", source="chat")
    st.remember("preference", "aisle seat on flights", source="tool")
    st.remember("fact", "met Sanjay at the Exampletown meetup", status="tentative",
                source="dream")
    st.daily_note_add("closed the Goa trip chat", day="2026-12-06")
    st.daily_note_add("coffee chat with Sanjay", day="2026-12-06")


def test_list_provenance_and_search(tmp_path):
    st = Store(str(tmp_path))
    _seed(st)
    all_rows = st.memory_list()
    assert len(all_rows) == 3
    row = [r for r in all_rows if "coffee" in r["text"]][0]
    assert row["source"] == "chat" and row["created"] > 0
    assert row["last_used"] is None and row["pinned"] is False
    assert row["kind"] == "fact" and row["status"] == "confirmed"
    hits = st.memory_list(query="coffee black")
    assert [h["text"] for h in hits] == ["Tester takes his coffee black"]
    assert st.memory_list(kind="preference") == [
        r for r in all_rows if r["kind"] == "preference"]
    assert st.memory_list(query="coffee", kind="preference") == []


def test_recall_marks_last_used(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Tester takes his coffee black")
    st.recall("coffee")
    row = st.memory_list()[0]
    assert row["last_used"] is not None
    assert abs(row["last_used"] - time.time()) < 60


def test_edit_pin_delete(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "old address: 12 MG Road")
    mid = st.memory_list()[0]["id"]
    out = st.memory_edit(mid, text="moved to Balewadi")
    assert out["text"] == "moved to Balewadi"
    assert st.recall("address") == []
    assert st.recall("Balewadi")
    out = st.memory_edit(mid, status="tentative")
    assert out["status"] == "tentative"
    try:
        st.memory_edit(mid, text="  ")
        raise SystemExit("expected ValueError")
    except ValueError:
        pass
    assert st.memory_edit(999) is None
    # pin sorts first and survives the dream pass
    st.remember("fact", "another fact entirely")
    out = st.memory_pin(mid, True)
    assert out["pinned"] is True
    assert st.memory_list()[0]["id"] == mid
    from stick import dream
    st.add_message("chat", "user", "forget the old guess please")
    src = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    ev = {"id": mid, "src": src, "quote": "forget the old guess"}
    res = dream.apply_proposal(st, {"add": [], "drop": [dict(ev)]})
    assert res["dropped"] == 0 and st.memory_get(mid) is not None
    assert st.memory_pin(mid, False)["pinned"] is False
    res = dream.apply_proposal(st, {"add": [], "drop": [dict(ev)]})
    assert res["dropped"] == 1 and st.memory_get(mid) is None   # retired: hidden
    assert st.db.execute("SELECT COUNT(*) FROM memory WHERE id=?",
                         (mid,)).fetchone()[0] == 1               # but kept
    assert st.memory_delete(999) is False


def test_notes_list_edit_delete(tmp_path):
    st = Store(str(tmp_path))
    _seed(st)
    notes = st.notes_list(days=30)
    assert len(notes) == 2
    assert notes[0]["day"] == "2026-12-06" and notes[0]["created"] > 0
    assert [n["text"] for n in st.notes_list(query="coffee")] == [
        "coffee chat with Sanjay"]
    assert st.notes_list(days=0) == []
    nid = notes[0]["id"]
    out = st.notes_edit(nid, "closed the Ladakh trip chat")
    assert out["text"] == "closed the Ladakh trip chat"
    try:
        st.notes_edit(nid, "   ")
        raise SystemExit("expected ValueError")
    except ValueError:
        pass
    assert st.notes_edit(999, "x") is None
    assert st.notes_delete(nid) is True
    assert st.notes_delete(nid) is False


def test_forget_preview_then_confirm(tmp_path):
    st = Store(str(tmp_path))
    _seed(st)
    prev = st.forget_preview("Sanjay")
    assert [m["text"] for m in prev["memories"]] == \
        ["met Sanjay at the Exampletown meetup"]
    assert [n["text"] for n in prev["notes"]] == ["coffee chat with Sanjay"]
    assert prev["token"] and prev["expires_in"] == 300
    # nothing removed yet
    assert len(st.memory_list()) == 3
    # wrong token confirms nothing
    assert st.forget_confirm("deadbeef") is None
    out = st.forget_confirm(prev["token"])
    assert out["removed_memories"] == 1 and out["removed_notes"] == 1
    assert len(st.memory_list()) == 2
    assert st.recall("Sanjay meetup") == []
    assert st.notes_list(query="Sanjay") == []
    # single use
    assert st.forget_confirm(prev["token"]) is None


def test_export_markdown(tmp_path):
    st = Store(str(tmp_path))
    _seed(st)
    md = st.memory_export()
    assert md.startswith("# Stick memory export")
    assert "## facts" in md and "## preferences" in md
    assert "Tester takes his coffee black" in md
    assert "source: chat" in md and "tentative" in md
    assert "## daily notes" in md
    assert "2026-12-06: closed the Goa trip chat" in md


def test_memory_endpoints(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        _seed(api.store)
        s, b = await req(api, "GET", "/v1/memory")
        d = json.loads(b)
        assert s == 200 and len(d["memories"]) == 3
        assert "source" in d["memories"][0] and \
            "last_used" in d["memories"][0]
        mid = [m for m in d["memories"]
               if "coffee" in m["text"]][0]["id"]
        s, b = await req(api, "GET", "/v1/memory?q=coffee+black")
        assert s == 200 and len(json.loads(b)["memories"]) == 1
        s, b = await req(api, "GET", "/v1/memory?kind=preference")
        assert len(json.loads(b)["memories"]) == 1
        s, _ = await req(api, "GET", "/v1/memory?limit=abc")
        assert s == 400
        # edit
        s, b = await req(api, "POST", "/v1/memory/edit",
                         {"id": mid, "text": "takes chai, no sugar"})
        assert s == 200 and json.loads(b)["text"] == "takes chai, no sugar"
        s, _ = await req(api, "POST", "/v1/memory/edit",
                         {"id": 999, "text": "x"})
        assert s == 404
        s, _ = await req(api, "POST", "/v1/memory/edit",
                         {"id": mid, "text": " "})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/memory/edit", {"text": "x"})
        assert s == 400
        # pin
        s, b = await req(api, "POST", "/v1/memory/pin",
                         {"id": mid, "pinned": True})
        assert s == 200 and json.loads(b)["pinned"] is True
        s, _ = await req(api, "POST", "/v1/memory/pin",
                         {"id": mid, "pinned": "yes"})
        assert s == 400
        # notes
        s, b = await req(api, "GET", "/v1/memory/notes?days=30")
        notes = json.loads(b)["notes"]
        assert s == 200 and len(notes) == 2
        s, b = await req(api, "POST", "/v1/memory/notes/edit",
                         {"id": notes[0]["id"], "text": "rewritten note"})
        assert s == 200 and json.loads(b)["text"] == "rewritten note"
        s, _ = await req(api, "DELETE",
                         f"/v1/memory/notes?id={notes[0]['id']}")
        assert s == 200
        s, _ = await req(api, "DELETE",
                         f"/v1/memory/notes?id={notes[0]['id']}")
        assert s == 404
        # export
        s, b = await req(api, "GET", "/v1/memory/export")
        md = json.loads(b)["markdown"]
        assert s == 200 and "takes chai, no sugar" in md
        # forget: preview then confirm
        s, b = await req(api, "POST", "/v1/memory/forget",
                         {"topic": "Sanjay"})
        prev = json.loads(b)
        assert s == 200 and len(prev["memories"]) == 1 and prev["token"]
        s, b = await req(api, "POST", "/v1/memory/forget/confirm",
                         {"token": prev["token"]})
        assert s == 200 and json.loads(b)["removed_memories"] == 1
        s, _ = await req(api, "POST", "/v1/memory/forget/confirm",
                         {"token": prev["token"]})
        assert s == 404
        s, _ = await req(api, "POST", "/v1/memory/forget", {"topic": " "})
        assert s == 400
        # delete one
        s, b = await req(api, "GET", "/v1/memory")
        mid = json.loads(b)["memories"][0]["id"]
        s, _ = await req(api, "DELETE", f"/v1/memory?id={mid}")
        assert s == 200
        s, _ = await req(api, "DELETE", f"/v1/memory?id={mid}")
        assert s == 404
        s, _ = await req(api, "DELETE", "/v1/memory?id=abc")
        assert s == 400
        # auth + method checks
        s, _ = await req(api, "GET", "/v1/memory", token=None)
        assert s == 401
        s, _ = await req(api, "PUT", "/v1/memory", {})
        assert s == 405
        s, _ = await req(api, "GET", "/v1/memory/forget")
        assert s == 405
        await api.stop()
    run(go())


def test_mem_review_fixes(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    st.remember("fact", "my cat is named Biscuit", source="chat")
    st.remember("fact", "pinned cat note about Biscuit", source="chat")
    pid = [m for m in st.memory_list() if "pinned" in m["text"]][0]["id"]
    st.memory_pin(pid, True)
    # MEM-1: model forget skips pinned
    assert st.forget("cat Biscuit") == 1
    assert st.memory_get(pid) is not None
    # MEM-11 CHANGED (solus/forget-real, register C7): a model-called forget
    # now leaves a tombstone, because a forgotten fact that a passive writer
    # puts back is the failure C7 records. His own words still lift it, so a
    # mistaken forget is recoverable by him.
    assert st.remember("fact", "Biscuit the cat again",
                       source="dream") is None
    assert not [m for m in st.memory_list() if "again" in m["text"]]
    for t in st.tombstones_list():          # lift every tombstone his own
        st.tombstone_delete(t["id"])        # words would lift
    st.remember("fact", "Biscuit the cat again", source="dream")
    assert [m for m in st.memory_list() if "again" in m["text"]]
    # MEM-12: app delete tombstones the exact text; MEM-14 any non-app
    again = [m for m in st.memory_list() if "again" in m["text"]][0]
    assert st.memory_delete(again["id"])
    st.remember("fact", "Biscuit the cat again", source="tool")
    st.remember("fact", "biscuit the CAT again!", source="dream")
    assert not [m for m in st.memory_list() if "again" in m["text"]]
    ts = st.tombstones_list()
    assert len(ts) == 1 and ts[0]["kind"] == "text"
    assert st.tombstone_delete(ts[0]["id"]) and not st.tombstones_list()
    # MEM-2/13/15: topic forget with history, watermark, purge detail
    st.db.execute("INSERT INTO history_archive(session, role, content, ts)"
                  " VALUES ('s','user','tell me about my cat Zorro',1)")
    st.db.execute("INSERT INTO task_notes(task_id, text, ts) VALUES"
                  " (1,'cat Zorro note',1)")
    st.db.commit()
    st.remember("fact", "cat Zorro lives here", source="chat")
    pv = st.forget_preview("cat Zorro")
    assert pv["history_matches"] == 2 and "stay" in pv["history_note"]
    assert len(pv["history_snippets"]["history_archive"]) == 1
    assert "app_history" in pv["history_note"]
    assert pv["matches"] == 1
    # a row added after the preview is kept
    st.db.execute("INSERT INTO history_archive(session, role, content, ts)"
                  " VALUES ('s','user','later cat Zorro talk',2)")
    st.db.commit()
    assert '"hist"' not in st.kv_get(f"forget:{pv['token']}")
    out = st.forget_confirm(pv["token"])
    assert out["history_kept"] == 2 and out["purged_history"] == 0
    st.remember("fact", "Zorro the cat", source="dream")
    assert not [m for m in st.memory_list() if "Zorro the" in m["text"]]
    pv = st.forget_preview("cat Zorro")
    st.db.execute("INSERT INTO history_archive(session, role, content, ts)"
                  " VALUES ('s','user','newest cat Zorro',3)")
    st.db.commit()
    out = st.forget_confirm(pv["token"], purge_history=True)
    assert out["purged_history"] == 3     # 2 archive + 1 task note
    assert st.db.execute("SELECT count(*) FROM history_archive WHERE "
                         "content LIKE '%newest%'").fetchone()[0] == 1
    assert st.db.execute("SELECT count(*) FROM history_archive WHERE "
                         "content='[removed]'").fetchone()[0] == 2   # blanked
    # whole words: "john" never hits "johnson"
    st.remember("fact", "johnson likes tea", source="chat")
    st.remember("fact", "john likes coffee", source="chat")
    pv = st.forget_preview("john likes")
    assert pv["matches"] == 1
    try:
        st.forget_preview("one two three four five six seven")
        assert False
    except ValueError:
        pass
    # one-word topics never tombstone a whole subject
    st.forget_confirm(st.forget_preview("Biscuit")["token"])
    assert not [t for t in st.tombstones_list()
                if t["label"].lower() == "biscuit"]
    st.remember("fact", "edit target row", source="chat")
    # MEM-4: edit cap, kind allowlist, source=app
    m = st.memory_list()[0]
    try:
        st.memory_edit(m["id"], kind="bogus")
        assert False
    except ValueError:
        pass
    try:
        st.memory_edit(m["id"], text="x" * 501)
        assert False
    except ValueError:
        pass
    assert st.memory_edit(m["id"], kind="lesson")["source"] == "app"
    # MEM-5: expired tokens purged on preview
    st.kv_set("forget:dead", '{"exp": 1}')
    st.forget_preview("anything here")
    assert st.kv_get("forget:dead") is None
    # MEM-7: FTS error falls back to a filtered LIKE, never unfiltered
    st.remember("fact", "alpha beta gamma")
    st.remember("fact", "unrelated zebra")
    real = st.db
    class Boom:
        def __getattr__(self, n): return getattr(real, n)
        def execute(self, q, *a):
            if "memory_fts MATCH" in q:
                import sqlite3
                raise sqlite3.OperationalError("boom")
            return real.execute(q, *a)
    st.db = Boom()
    got = st.memory_list(query="alpha")
    st.db = real
    assert [g["text"] for g in got] == ["alpha beta gamma"]


def test_forget_purge_covers_app_log_task_events_and_trash(tmp_path):
    from stick import appapi
    st = Store(str(tmp_path))
    schema = [x for x in vars(appapi).values()
              if isinstance(x, list) and x
              and any("app_history" in str(s) for s in x)][0]
    for stmt in schema:
        st.db.execute(stmt)
    st.db.execute("INSERT INTO app_history(role,type,text,extra,ts)"
                  " VALUES ('user','reply','my cat Zorro is sick','{\"a\":1}',1)")
    st.db.execute("INSERT INTO app_history(role,type,text,extra,ts)"
                  " VALUES ('user','reply','unrelated',NULL,2)")
    tid = st.task_create("t", "b")
    st.db.execute("INSERT INTO task_events(task_id,ts,kind,name,ok,detail)"
                  " VALUES (?,1,'tool','web_fetch',1,'page about cat Zorro')",
                  (tid,))
    st.db.execute("INSERT INTO session_trash(id,title,rows_json,deleted)"
                  " VALUES ('k','chat',?,1)",
                  (json.dumps([["user", "cat Zorro vet", 1],
                               ["assistant", "ok", 2]]),))
    st.db.commit()
    pv = st.forget_preview("cat Zorro")
    assert pv["history_detail"].get("app_history") == 1
    assert pv["history_detail"].get("task_events") == 1
    assert pv["history_detail"].get("session_trash") == 1
    out = st.forget_confirm(pv["token"], purge_history=True)
    assert out["purged_detail"]["app_history"] == 1
    rows = st.db.execute("SELECT text, extra FROM app_history"
                         " ORDER BY id").fetchall()
    assert rows[0][0] == "[removed]" and rows[0][1] is None
    assert rows[1][0] == "unrelated"
    # the search index forgot it too
    hit = st.db.execute("SELECT count(*) FROM app_history_fts"
                        " WHERE app_history_fts MATCH 'Zorro'").fetchone()[0]
    assert hit == 0
    assert st.db.execute("SELECT detail FROM task_events").fetchone()[0] \
        == "[removed]"
    rj = json.loads(st.db.execute(
        "SELECT rows_json FROM session_trash").fetchone()[0])
    assert rj[0][1] == "[removed]" and rj[1][1] == "ok"
