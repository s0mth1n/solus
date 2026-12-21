"""Survey 13: memory_import round-trips the export format as tentative facts."""
import asyncio

from solus.store import Store
from test_core import make_app


def run(c):
    return asyncio.run(c)


def test_import_on_empty_store_stages_everything_tentative(tmp_path):
    """An empty install rebuilds its memory from the export, every fact
    tentative with source 'import'."""
    src = Store(str(tmp_path / "a"))
    src.remember("fact", "lives in Exampletown", source="chat")
    src.remember("preference", "terse replies", source="chat")
    md = src.memory_export()
    dst = Store(str(tmp_path / "b"))
    counts = dst.memory_import(md)
    assert counts == {"staged": 2, "skipped": 0, "notes": 0}
    rows = dst.db.execute(
        "SELECT text, status, source FROM memory ORDER BY id").fetchall()
    assert [r["text"] for r in rows] == ["lives in Exampletown", "terse replies"]
    assert all(r["status"] == "tentative" for r in rows)
    assert all(r["source"] == "import" for r in rows)


def test_import_round_trip_adds_nothing_on_the_same_install(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "lives in Exampletown", source="chat")
    st.remember("fact", "budget is 500", source="chat")
    counts = st.memory_import(st.memory_export())
    assert counts["staged"] == 0 and counts["skipped"] == 2
    assert st.db.execute("SELECT count(*) c FROM memory"
                         ).fetchone()["c"] == 2


def test_import_restores_daily_notes_once(tmp_path):
    src = Store(str(tmp_path / "a"))
    src.db.execute("INSERT INTO daily_notes(day, text, ts) VALUES"
                   " ('2026-12-01', 'a long day', 1)")
    src.db.commit()
    md = src.memory_export()
    dst = Store(str(tmp_path / "b"))
    assert dst.memory_import(md)["notes"] == 1
    assert dst.memory_import(md)["notes"] == 0     # dedupe on re-import
    rows = dst.db.execute("SELECT day, text FROM daily_notes").fetchall()
    assert [(r["day"], r["text"]) for r in rows] == [("2026-12-01", "a long day")]


def test_appapi_memory_import_route(tmp_path):
    from test_appapi import make, req
    async def go():
        api, _ = make(tmp_path, on_message=lambda item: None)
        await api.start()
        st = api.store
        st.remember("fact", "lives in Exampletown", source="chat")
        md = st.memory_export()
        # same install: nothing staged
        s, r = await req(api, "POST", "/v1/memory/import", {"text": md})
        import json
        r = json.loads(r)
        assert s == 200 and r["ok"] and r["staged"] == 0 and r["skipped"] == 1
        await api.stop()
    run(go())
def test_telegram_document_export_routes_to_import(tmp_path):
    """A memory export sent as a document is imported, not chatted about:
    one ack line with the staged counts."""
    app, srv = make_app(tmp_path, [])
    app.store.remember("fact", "lives in Exampletown", source="chat")
    md = app.store.memory_export()
    # empty the store as a fresh install would be, keeping the export
    app.store.db.execute("DELETE FROM memory")
    app.store.db.commit()

    async def go():
        item = {"message_id": 1, "text": "",
                "document_file_id": "doc1", "document_name": "export.md"}
        async def file_bytes(fid):
            return md.encode()
        app.tg.file_bytes = file_bytes
        await app._handle_inner(item)
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any("Memory import: 1 staged as tentative" in t for t in said)
        rows = app.store.db.execute(
            "SELECT status FROM memory WHERE text='lives in Exampletown'").fetchall()
        assert rows and rows[0]["status"] == "tentative"
    run(go())
    srv.stop()
