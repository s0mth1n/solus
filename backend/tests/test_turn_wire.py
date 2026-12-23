"""Real wiring: POST /v1/message -> events carry msg_id, and turn_end
comes after the work of delegated tasks, not before."""
import asyncio
import json
import urllib.request

from stick import appapi
from tests.test_core import make_app


def _post(api, text):
    r = urllib.request.Request(
        f"http://127.0.0.1:{api.port}/v1/message",
        data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + api.token})
    return json.loads(urllib.request.urlopen(r).read())


def test_wire_events_carry_msg_id(tmp_path):
    async def go():
        app, srv = make_app(tmp_path, {"front": [{"content": "hi"}],
                                       "worker": [{"content": "x"}]})
        api = appapi.register(app)
        app.appapi = api
        api.port = 0
        await api.start()
        sent = (await asyncio.to_thread(_post, api, "hello"))["msg_id"]
        await asyncio.sleep(1.5)
        evs = {e["type"]: e for e in api.events_since(0)}
        assert evs["turn_start"]["msg_id"] == sent
        assert evs["turn_end"]["msg_id"] == sent
        await api.stop()
    asyncio.run(go())


def test_turn_end_waits_for_open_task(tmp_path):
    async def go():
        app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                       "worker": [{"content": "x"}]})
        api = appapi.register(app)
        app.appapi = api
        tid = app.store.task_create("t", "b", origin_msg=-5)
        app._end_turn(-5, 0.0)
        types = [e["type"] for e in api.events_since(0)]
        assert "turn_end" not in types
        app.store.task_finish(tid, "done", "ok", [])
        app._close_turn_if_done(-5)
        types = [e["type"] for e in api.events_since(0)]
        assert types.count("turn_end") == 1
        app._close_turn_if_done(-5)
        assert [e["type"] for e in api.events_since(0)].count("turn_end") == 1
    asyncio.run(go())
