"""Commitments ledger, memory-file routes, memory confirm, /new boundary."""
import json

from test_appapi import make, req, run


def test_commitments_roundtrip_and_errors(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        a = api.store.commitment_add("send Asha the report", due=100.0,
                                     source_message_id=7)
        b = api.store.commitment_add("call dad")
        assert api.store.commitment_add("Call dad")["id"] == b["id"]   # dedupe
        for bad in ("", "   "):
            try:
                api.store.commitment_add(bad)
                assert False
            except ValueError:
                pass
        await api.start()
        s, r = await req(api, "GET", "/v1/commitments")
        d = json.loads(r)
        assert s == 200 and [c["id"] for c in d["commitments"]] == [a["id"], b["id"]]
        assert set(d["commitments"][0]) == {"id", "text", "due",
            "source_message_id", "status", "created_at"}
        s, r = await req(api, "POST", "/v1/commitments/status",
                         {"id": a["id"], "status": "done"})
        assert s == 200 and json.loads(r)["commitment"]["status"] == "done"
        s, r = await req(api, "GET", "/v1/commitments?status=done")
        assert len(json.loads(r)["commitments"]) == 1
        s, r = await req(api, "GET", "/v1/commitments?status=all")
        assert len(json.loads(r)["commitments"]) == 2
        assert (await req(api, "GET", "/v1/commitments?status=x"))[0] == 400
        assert (await req(api, "POST", "/v1/commitments/status",
                          {"id": a["id"], "status": "x"}))[0] == 400
        assert (await req(api, "POST", "/v1/commitments/status",
                          {"id": 999, "status": "done"}))[0] == 404
        assert (await req(api, "POST", "/v1/commitments/status",
                          {"id": "1; drop", "status": "done"}))[0] == 400
        assert (await req(api, "GET", "/v1/commitments", token=None))[0] in (401, 403)
        await api.stop()
    run(go())


def test_commitments_due_and_huge_unicode(tmp_path):
    api, _ = make(tmp_path)
    c = api.store.commitment_add("é" * 5000, due=50.0)
    assert len(c["text"]) == 300
    assert [x["id"] for x in api.store.commitments_due(60.0)] == [c["id"]]
    assert api.store.commitments_due(10.0) == []
    try:
        api.store.commitment_add("x", due=float("nan"))
        assert False
    except ValueError:
        pass


def test_memory_file_people_projects_routes(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        for name in ("people", "projects"):
            s, r = await req(api, "GET", f"/v1/memory/file/{name}")
            d = json.loads(r)
            assert s == 200 and d["limit"] == 6000 and "text" in d
            s, r = await req(api, "POST", f"/v1/memory/file/{name}",
                             {"text": "- Asha is his sister\n"})
            assert s == 200 and json.loads(r)["used"] > 0
            s, r = await req(api, "POST", f"/v1/memory/file/{name}",
                             {"text": "x" * 7000})
            d = json.loads(r)
            assert s == 413 and d["limit"] == 6000 and d["used"] == 7000
        assert (await req(api, "GET", "/v1/memory/file/nope"))[0] == 404
        await api.stop()
    run(go())


def test_memory_edit_confirms_tentative(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        api.store.remember("fact", "likes chai", status="tentative",
                           source="dream")
        mid = api.store.memory_list()[0]["id"]
        await api.start()
        s, r = await req(api, "POST", "/v1/memory/edit",
                         {"id": mid, "status": "confirmed"})
        assert s == 200 and json.loads(r)["status"] == "confirmed"
        assert (await req(api, "POST", "/v1/memory/edit",
                          {"id": mid, "status": "bogus"}))[0] == 400
        await api.stop()
    run(go())


def test_boundary_event_is_history_and_clears_nothing(tmp_path):
    api, _ = make(tmp_path)
    api.emit("reply", text="hello")
    api.emit("boundary", text="New topic", ts_ms=1)
    api.emit("reply", text="again")
    rows = api.store.db.execute(
        "SELECT type FROM app_history ORDER BY id").fetchall()
    assert [r["type"] for r in rows] == ["reply", "boundary", "reply"]
    assert "queued" in __import__("stick.appapi", fromlist=["x"]).EVENT_TYPES


def test_history_replay_includes_boundary(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        api.emit("reply", text="hello")
        api.emit("boundary", text="New topic", ts_ms=5)
        api.emit("reply", text="again")
        await api.start()
        s, r = await req(api, "GET", "/v1/history")
        await api.stop()
        return s, json.loads(r)
    s, d = run(go())
    rows = d.get("messages") or d.get("history") or d.get("rows") or []
    print(d)
    assert s == 200
    assert [m["type"] for m in rows] == ["reply", "boundary", "reply"]
    b = rows[1]
    assert b["text"] == "New topic" and "ts" in b and "id" in b


def test_events_replay_includes_boundary_and_queued(tmp_path):
    api, _ = make(tmp_path)
    api.emit("reply", text="hello")
    api.emit("boundary", text="New topic", ts_ms=5)
    api.emit("queued", title="t", position=1)
    evs = api.events_since(0)
    assert [e["type"] for e in evs] == ["reply", "boundary", "queued"]
    assert evs[1]["text"] == "New topic" and evs[1]["ts_ms"] == 5
    assert evs[2]["position"] == 1


def test_boundary_survives_outbox_pruning(tmp_path, monkeypatch):
    from stick import appapi
    monkeypatch.setattr(appapi, "MAX_OUTBOX", 20)
    api, _ = make(tmp_path)
    api.emit("boundary", text="New topic", ts_ms=1)
    for i in range(60):
        api.emit("reply", text=f"m{i}")
    types = [e["type"] for e in api.events_since(0)]
    assert types[0] == "boundary" and types.count("boundary") == 1
    assert types.count("reply") <= 20
