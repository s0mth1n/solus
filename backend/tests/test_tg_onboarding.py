import asyncio
import json
import os

from stick import onboarding as ob
from stick.config import load
from tests.test_approval_fields import make_api, req as areq

TOKEN = "123456789:" + "A" * 35


def run(c):
    return asyncio.run(c)


def test_onboarding_flow_over_http_never_leaks_the_token(tmp_path):
    async def go():
        api = make_api(tmp_path, [])
        await api.start()
        o = []
        o.append(await areq(api, "POST", "/v1/telegram/onboarding/start", {}))
        pid = o[0][1]["pairing_id"]
        base = f"/v1/telegram/onboarding/{pid}"
        o.append(await areq(api, "GET", base))
        o.append(await areq(api, "POST", base + "/apply", {"allowed_user_ids": ["42"]}))
        o.append(await areq(api, "POST", base + "/token", {"bot_token": "nope"}))
        o.append(await areq(api, "POST", base + "/token", {"bot_token": TOKEN}))
        o.append(await areq(api, "GET", base))
        o.append(await areq(api, "POST", base + "/apply", {"allowed_user_ids": ["x"]}))
        o.append(await areq(api, "POST", base + "/apply", {"allowed_user_ids": ["42", 7]}))
        o.append(await areq(api, "GET", base))
        o.append(await areq(api, "DELETE", "/v1/telegram/onboarding/tg-none"))
        await api.stop()
        return o
    o = run(go())
    assert o[0][0] == 200 and set(o[0][1]) >= {"pairing_id", "qr_payload", "deep_link", "expires_at"}
    assert o[1][1] == {"state": "waiting"}
    assert o[2][0] == 409 and o[3][0] == 400
    assert o[4][1] == {"state": "confirmed"} and o[5][1]["state"] == "confirmed"
    assert o[6][0] == 400
    assert o[7][1]["ok"] and o[8][0] == 404 and o[9][1] == {"ok": True}
    assert TOKEN not in json.dumps(o)
    saved = json.load(open(os.path.join(tmp_path, "telegram.json")))
    assert saved["allowed_users"] == [7, 42]
    assert oct(os.stat(os.path.join(tmp_path, "telegram.json")).st_mode & 0o777) == "0o600"


def test_pairing_expires(tmp_path):
    t = [1000.0]
    o = ob.Onboarding(str(tmp_path), now=lambda: t[0])
    pid = o.start()["pairing_id"]
    t[0] += ob.TTL + 1
    assert o.status(pid)["state"] == "expired"
    try:
        o.submit_token(pid, TOKEN)
        assert False
    except ob.OnboardingError as e:
        assert e.status == 409


def test_saved_pairing_enables_telegram_on_load(tmp_path, monkeypatch):
    monkeypatch.delenv("STICK_TG_TOKEN", raising=False)
    o = ob.Onboarding(str(tmp_path))
    pid = o.start()["pairing_id"]
    o.submit_token(pid, TOKEN)
    o.apply(pid, ["42"])
    monkeypatch.delenv("STICK_TG_TOKEN", raising=False)
    cfg_path = tmp_path / "c.json"
    cfg_path.write_text(json.dumps({
        "providers": [{"name": "p", "base_url": "http://x/v1", "api_key_env": "K", "model": "m"}], "paths": {"data": str(tmp_path)}}))
    cfg = load(str(cfg_path))
    assert cfg.telegram_enabled and cfg.allowed_users == [42]
