import asyncio
import json
import os

from tests.test_approval_fields import make_api, req as areq

SECRET = "xoxb-" + "9" * 30


def run(c):
    return asyncio.run(c)


def test_six_platforms_secrets_are_write_only(tmp_path):
    async def go():
        api = make_api(tmp_path, [])
        await api.start()
        o = []
        o.append(await areq(api, "GET", "/v1/messaging"))
        o.append(await areq(api, "POST", "/v1/messaging/slack",
                            {"enabled": True, "fields": {"bot_token": SECRET}}))
        o.append(await areq(api, "POST", "/v1/messaging/slack",
                            {"fields": {"bot_token": SECRET, "app_token": "xapp-" + "1" * 20,
                                        "allowed_user_ids": "U1,U2"}}))
        o.append(await areq(api, "POST", "/v1/messaging/slack",
                            {"fields": {"bot_token": SECRET, "app_token": "xapp-" + "1" * 20,
                                        "allowed_user_ids": ["123", "456"]}}))
        o.append(await areq(api, "POST", "/v1/messaging/slack", {"enabled": True}))
        o.append(await areq(api, "GET", "/v1/messaging/slack"))
        o.append(await areq(api, "POST", "/v1/messaging/nope", {}))
        o.append(await areq(api, "POST", "/v1/messaging/slack", {"fields": {"zzz": "1"}}))
        o.append(await areq(api, "POST", "/v1/messaging/slack", {"clear": ["bot_token"]}))
        o.append(await areq(api, "POST", "/v1/messaging/slack",
                            {"enabled": False, "clear": ["bot_token"]}))
        await api.stop()
        return o
    o = run(go())
    ids = [p["id"] for p in o[0][1]["platforms"]]
    # matrix and teams joined the list with row 93: both send outbound through
    # stick/channels.py, neither runs a gateway, so both stay runtime False
    assert ids == ["telegram", "whatsapp", "discord", "slack", "signal",
                   "matrix", "teams", "email"]
    assert o[1][0] == 400                          # enabling needs every required field
    assert o[2][0] == 400                          # non numeric ids refused
    assert o[3][0] == 200 and o[3][1]["status"] == "off"
    assert o[4][0] == 200 and o[4][1]["enabled"] and o[4][1]["status"] == "saved"
    sl = o[5][1]
    bt = next(f for f in sl["fields"] if f["key"] == "bot_token")
    assert bt["set"] and "value" not in bt
    assert next(f for f in sl["fields"] if f["key"] == "allowed_user_ids")["value"] == "123,456"
    assert o[6][0] == 404 and o[7][0] == 400
    assert o[8][0] == 400                          # cannot clear a field of a live one
    assert o[9][1]["status"] == "needs setup" and not o[9][1]["enabled"]
    assert SECRET not in json.dumps(o)
    p = os.path.join(tmp_path, "messaging.json")
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
