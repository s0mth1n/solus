import asyncio
import json
import os

from stick import providerenv as pe, redact
from tests.test_approval_fields import make_api, req as areq

KEY = "sk-or-v1-" + "abcdef0123456789" * 3


def run(c):
    return asyncio.run(c)


def test_mask_rules():
    assert pe.mask("") == "" and pe.mask("abc") == "\u2022\u2022\u2022"
    assert pe.mask("12345678") == "\u2022" * 8
    assert pe.mask("123456789") == "1234...6789"


def test_provider_env_is_write_only_and_redacted(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    async def go():
        api = make_api(tmp_path, [])
        await api.start()
        o = []
        o.append(await areq(api, "GET", "/v1/provider-env"))
        o.append(await areq(api, "POST", "/v1/provider-env",
                            {"env": "OPENROUTER_API_KEY", "value": KEY}))
        o.append(await areq(api, "POST", "/v1/provider-env",
                            {"env": "NOT_A_PROVIDER_KEY", "value": KEY}))
        o.append(await areq(api, "POST", "/v1/provider-env",
                            {"env": "OPENROUTER_API_KEY", "value": "short"}))
        o.append(await areq(api, "GET", "/v1/provider-env"))
        scrubbed = redact.redact(f"the key is {KEY} ok")
        o.append(await areq(api, "DELETE", "/v1/provider-env?env=OPENROUTER_API_KEY"))
        o.append(await areq(api, "GET", "/v1/provider-env"))
        await api.stop()
        return o, scrubbed
    o, scrubbed = run(go())
    rows = {r["env"]: r for r in o[0][1]["keys"]}
    assert "OPENROUTER_API_KEY" in rows and not rows["OPENROUTER_API_KEY"]["set"]
    assert o[1][0] == 200 and o[1][1]["hint"] == KEY[:4] + "..." + KEY[-4:]
    assert o[2][0] == 404 and o[3][0] == 400
    after = {r["env"]: r for r in o[4][1]["keys"]}
    assert after["OPENROUTER_API_KEY"]["set"] and after["OPENROUTER_API_KEY"]["source"] == "app"
    assert KEY not in json.dumps(o)
    assert KEY not in scrubbed and "[redacted]" in scrubbed
    assert not {r["env"]: r for r in o[6][1]["keys"]}["OPENROUTER_API_KEY"]["set"]
    assert "OPENROUTER_API_KEY" not in os.environ


def test_saved_keys_load_at_start(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    p = pe.ProviderEnv(str(tmp_path))
    p.set("GROQ_API_KEY", "gsk_" + "z" * 30)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    pe.ProviderEnv(str(tmp_path)).load_into_env()
    assert os.environ["GROQ_API_KEY"].startswith("gsk_")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
