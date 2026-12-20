import base64, json
from test_appapi import make, req, run
from test_wa_import import ANDROID, IOS


def test_import_api_flow(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        kicks = []
        api.on_control = lambda a: kicks.append(a) or {}
        await api.start()
        assert (await req(api, "POST", "/v1/import/whatsapp", {}))[0] == 400
        assert (await req(api, "POST", "/v1/import/whatsapp", {"text": "not a chat"}))[0] == 400
        assert (await req(api, "POST", "/v1/import/whatsapp", {"data_b64": "@@@"}))[0] == 400
        assert (await req(api, "POST", "/v1/import/whatsapp", {"text": IOS, "name": 5}))[0] == 400
        s, r = await req(api, "POST", "/v1/import/whatsapp",
                         {"data_b64": base64.b64encode(ANDROID.encode()).decode(), "name": "Asha"})
        d = json.loads(r)["import"]
        assert s == 200 and d["status"] == "staged" and d["total"] == 4
        assert {x["name"] for x in d["senders"]} == {"Asha", "Tester"}
        iid = d["id"]
        assert (await req(api, "POST", "/v1/import/start", {"id": iid, "owner_name": "Nobody"}))[0] == 400
        assert (await req(api, "POST", "/v1/import/start", {"id": 999, "owner_name": "x"}))[0] == 404
        assert (await req(api, "POST", "/v1/import/start", {"id": "1;x", "owner_name": "x"}))[0] == 400
        s, r = await req(api, "POST", "/v1/import/start", {"id": iid, "owner_name": "Tester", "approve": True})
        assert s == 200 and json.loads(r)["import"]["status"] == "running" and kicks == ["import_kick"]
        assert (await req(api, "POST", "/v1/import/start", {"id": iid, "owner_name": "Tester", "approve": True}))[0] == 409
        s, r = await req(api, "GET", f"/v1/import?id={iid}")
        assert json.loads(r)["import"]["owner_name"] == "Tester"
        assert (await req(api, "GET", "/v1/import?id=999"))[0] == 404
        s, r = await req(api, "POST", "/v1/import/pause", {"id": iid})
        assert json.loads(r)["import"]["status"] == "paused"
        s, r = await req(api, "POST", "/v1/import/resume", {"id": iid, "owner_name": "Tester", "approve": True})
        assert json.loads(r)["import"]["status"] == "running"
        s, r = await req(api, "POST", "/v1/import/cancel", {"id": iid})
        assert json.loads(r)["import"]["status"] == "cancelled"
        s, r = await req(api, "GET", "/v1/import")
        assert [i["id"] for i in json.loads(r)["imports"]] == [iid]
        assert (await req(api, "GET", "/v1/import", token=None))[0] in (401, 403)
    run(go())
