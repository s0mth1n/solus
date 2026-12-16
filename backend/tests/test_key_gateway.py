"""The key gateway: one owner for the keys, one budget per ACCOUNT.

The problem these tests pin down (12-16): four keys sat in the config as
four chain entries, each instance counted its own quota and its own
cooldowns, and a turn still ended in "rate limited" while a key with room
sat idle. The audit's measurement made the shape exact: four keys on four
accounts sustained 157 RPM with zero 429s; four keys on ONE account got
54 RPM, 14 429s, every key's pace halved and three benched, because a 429
cascade punished each key in turn. So the budget belongs to the account, a
429 cools the account (never each key), and which keys share an account is
measured rather than assumed.

What is measured here, not assumed:
  * rotation: sequential requests land on different keys;
  * a 429 honours the server's Retry-After and cools the ACCOUNT; the same
    request is served by another account's key, and no key is benched;
  * the last eligible key is never benched: it is retried in place;
  * capacity is per ACCOUNT: two keys on one account are one ceiling, and a
    429 there does not bench either key;
  * the grouping is discovered by exhausting one key and probing the rest,
    and cached by env var name only;
  * an unmeasured grouping caps the whole pool so it cannot overrun;
  * a key that cannot call a model is not capacity for it (probe + 404),
    and a 403 is not a dead key until the vendor says so;
  * everything busy answers with the wait it actually expects;
  * no key value ever reaches a body, a status line or the stats.
"""
import asyncio
import json
import os
import time

import httpx
import pytest

from solus.config import Config, Provider
from solus.gateway import Busy, Gateway, KeyGateway, UnknownModel

SECRET = "nvapi-TESTSECRET-never-print-me"


def _gw(tmp_path, monkeypatch, n=3, same_host=False, known=True, **cfgkw):
    provs = []
    for i in range(1, n + 1):
        provs.append(Provider(
            name=f"k{i}",
            base_url="http://pool.local/v1" if same_host
            else f"http://k{i}.local/v1",
            api_key_env=f"K_{i}", model="m1", timeout=10))
        monkeypatch.setenv(f"K_{i}", SECRET)
    gw = KeyGateway(Config(telegram_token_env="T", allowed_users=[1],
                           providers=provs, data_dir=str(tmp_path),
                           **cfgkw))
    if known:
        # a measured grouping, so the conservative pool cap does not apply
        gw._grouping_known = True
        gw._grouping_note = "measured (test)"
        gw._sync_unknown_cap()
    return gw


def _ok(content="ok"):
    return httpx.Response(200, json={
        "id": "cmpl-1", "object": "chat.completion",
        "choices": [{"index": 0, "message": {"role": "assistant",
                                             "content": content},
                     "finish_reason": "stop"}],
        "usage": {"total_tokens": 3}})


def _transport(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _call(gw, model="m1"):
    return asyncio.run(gw.forward({"model": model,
                                   "messages": [{"role": "user",
                                                 "content": "hi"}]}))


def test_rotation_spreads_requests_over_the_keys(tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=3)
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        return _ok()
    gw._client = _transport(handler)
    for _ in range(3):
        status, _h, _b = _call(gw)
        assert status == 200
    assert len(set(seen)) == 3, seen      # every key served a call


def test_a_429_cools_the_account_and_the_request_still_lands(
        tmp_path, monkeypatch):
    """The account that said 429 cools for the window IT named; the request
    lands on another account's key; the key itself is NOT benched, because
    benching each key in turn is the cascade that made a shared account
    worse than one key."""
    gw = _gw(tmp_path, monkeypatch, n=2)
    seen = []

    async def handler(request):
        host = request.url.host
        seen.append(host)
        if host == "k1.local":
            return httpx.Response(429, headers={"Retry-After": "7"},
                                  json={"error": "rate"})
        return _ok()
    gw._client = _transport(handler)

    status, _h, body = _call(gw)
    assert status == 200, body
    assert json.loads(body)["choices"][0]["message"]["content"] == "ok"
    left = gw._accts["k1"].down_until - time.time()
    assert 5 < left <= 8, left            # the server's own number
    assert gw._down_until.get("k1", 0) == 0, "the key was benched for a 429"
    assert gw.stats["rotations"] == 1

    seen.clear()
    status, _h, _b = _call(gw)
    assert status == 200
    assert seen == ["k2.local"], seen     # the cooling account stayed quiet


def test_a_shared_account_does_not_bench_its_keys(tmp_path, monkeypatch):
    """Two keys, one account: the 429 is the account's, so neither key goes
    on the bench and the account is the thing that waits."""
    gw = _gw(tmp_path, monkeypatch, n=2, same_host=True,
             gateway_account_rpm=40)
    for p in gw.cfg.providers:
        p.account = "one-account"
    gw._build_accounts()

    async def handler(request):
        return httpx.Response(429, headers={"Retry-After": "12"},
                              json={"error": "rate"})
    gw._client = _transport(handler)

    with pytest.raises(Busy) as err:
        _call(gw)
    assert 10 <= err.value.wait <= 13, err.value.wait
    assert not gw._down_until, gw._down_until   # nothing benched
    snap = gw.snapshot()
    assert all(k["state"] == "ready" for k in snap["keys"]), snap["keys"]
    assert snap["accounts"]["one-account"]["cooldown_s"] > 5


def test_the_last_eligible_key_is_retried_in_place_never_benched(
        tmp_path, monkeypatch):
    """One key, a short 429: it is the only thing that can serve, so a bench
    would park the turn on a cooldown it caused itself. It waits the window
    it named and retries in place."""
    gw = _gw(tmp_path, monkeypatch, n=1)
    hits = []

    async def handler(request):
        hits.append(time.time())
        if len(hits) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.2"},
                                  json={"error": "rate"})
        return _ok()
    gw._client = _transport(handler)

    status, _h, body = _call(gw)
    assert status == 200, body
    assert len(hits) == 2, hits            # retried the same key, in place
    assert gw._down_until.get("k1", 0) == 0, "the lone key was benched"
    assert hits[1] - hits[0] >= 0.2


def test_the_last_key_answers_429_when_the_wait_is_long(
        tmp_path, monkeypatch):
    """A long window on the only key is not slept through: the client is
    told the real number, which is what the app says to him."""
    gw = _gw(tmp_path, monkeypatch, n=1)

    async def handler(request):
        return httpx.Response(429, headers={"Retry-After": "45"},
                              json={"error": "rate"})
    gw._client = _transport(handler)
    t0 = time.time()
    with pytest.raises(Busy) as err:
        _call(gw)
    assert time.time() - t0 < 5, "it slept instead of answering"
    assert 40 <= err.value.wait <= 46, err.value.wait


def test_capacity_is_per_account_not_per_key(tmp_path, monkeypatch):
    """Two keys on one account are one 40 RPM tier, not two: the published
    ceiling belongs to the account, so the pool counts it once."""
    gw = _gw(tmp_path, monkeypatch, n=2, same_host=True,
             gateway_account_rpm=2, gateway_account_rpd=1000)
    for p in gw.cfg.providers:
        p.account = "one-account"
    gw._build_accounts()
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        return _ok()
    gw._client = _transport(handler)

    assert _call(gw)[0] == 200
    assert _call(gw)[0] == 200
    assert len(gw._accts["one-account"].reqs) == 2
    # the third request inside the same minute has no room anywhere
    with pytest.raises(Busy) as err:
        _call(gw)
    assert err.value.wait > 10, err.value.wait
    assert len(seen) == 2, seen
    assert not gw._down_until, gw._down_until   # and nobody is benched


def test_two_accounts_each_keep_their_own_ceiling(tmp_path, monkeypatch):
    """The same shape with the keys on separate accounts serves the third
    request: the ceiling is per account, so two accounts are two."""
    gw = _gw(tmp_path, monkeypatch, n=2, gateway_account_rpm=2,
             gateway_account_rpd=1000)
    for p in gw.cfg.providers:
        p.account = f"acct-{p.name}"
    gw._build_accounts()

    async def handler(request):
        return _ok()
    gw._client = _transport(handler)
    for _ in range(4):
        assert _call(gw)[0] == 200


def test_an_unmeasured_grouping_caps_the_whole_pool(tmp_path, monkeypatch):
    """A grouping nobody measured cannot be trusted to add up, so the pool
    is capped at one account's ceiling until it is: it can never overrun a
    shared account, and the cap says so in the stats."""
    gw = _gw(tmp_path, monkeypatch, n=3, known=False,
             gateway_account_rpm=2, gateway_account_rpd=1000)
    served = []

    async def handler(request):
        served.append(request.url.host)
        return _ok()
    gw._client = _transport(handler)

    assert _call(gw)[0] == 200
    assert _call(gw)[0] == 200
    with pytest.raises(Busy) as err:
        _call(gw)
    assert err.value.wait > 10, err.value.wait
    assert len(served) == 2, served        # 3 keys, but one account's worth
    snap = gw.snapshot()
    assert snap["grouping"]["known"] is False
    assert snap["grouping"]["pool_cap_rpm"] == 2


def test_discovery_finds_the_keys_that_share_an_account(
        tmp_path, monkeypatch):
    """The vendor exposes no account id and no rate headers, so the grouping
    is measured: exhaust one key until it is throttled, then ask each other
    key once. A key that 429s while that account is cooling is on it; a key
    that answers is on a different, healthy account. The next lead comes
    from the keys that answered, so nothing ever waits out a cooldown."""
    gw = _gw(tmp_path, monkeypatch, n=4, known=False)
    acct = {"k1.local": "a", "k2.local": "a", "k3.local": "b",
            "k4.local": "b"}
    counts = {"a": 0, "b": 0}

    async def handler(request):
        a = acct[request.url.host]
        counts[a] += 1
        if counts[a] > 3:                 # each account's ceiling is 3
            return httpx.Response(429, headers={"Retry-After": "60"},
                                  json={"error": "rate"})
        return _ok()
    gw._client = _transport(handler)

    t0 = time.time()
    found = asyncio.run(gw.discover_accounts(persist=True))
    took = time.time() - t0
    groups = sorted(sorted(g) for g in found["groups"])
    assert groups == [["K_1", "K_2"], ["K_3", "K_4"]], found
    assert found["known"] is True, found
    assert found["ceiling"] == 3, found
    assert took < 5, took                  # no cooldown is waited out
    assert gw.account_of(gw.cfg.providers[0]) == gw.account_of(
        gw.cfg.providers[1])
    assert gw.account_of(gw.cfg.providers[2]) != gw.account_of(
        gw.cfg.providers[0])
    # the cache names env vars, never a key value
    cache = open(gw._cache_path(), encoding="utf-8").read()
    assert "K_1" in cache and SECRET not in cache
    assert gw.load_grouping() is True      # a restart reuses it, no burst


def test_discovery_says_uncertain_when_nothing_is_throttled(
        tmp_path, monkeypatch):
    """Two accounts can saturate in the same second, and a clustering
    discovery would then call them one account. The sequenced probe cannot
    make that mistake, and when it cannot measure at all it says so: an
    uncertain grouping keeps the conservative cap instead of guessing."""
    gw = _gw(tmp_path, monkeypatch, n=3, known=False)

    async def handler(request):
        return _ok()                       # never throttles
    gw._client = _transport(handler)

    found = asyncio.run(gw.discover_accounts(persist=True))
    assert found["known"] is False, found
    assert found["uncertain"], found
    assert "uncertain" in found["note"], found
    assert gw._grouping_known is False
    assert gw._pool_cap == gw._declared_rpm()   # the cap is still on
    assert not os.path.exists(gw._cache_path())  # nothing wrong cached


def test_discovery_says_uncertain_when_a_probe_errors(
        tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=2, known=False)
    counts = {"n": 0}

    async def handler(request):
        if request.url.host == "k1.local":
            counts["n"] += 1
            if counts["n"] > 2:
                return httpx.Response(429, headers={"Retry-After": "60"},
                                      json={"error": "rate"})
            return _ok()
        return httpx.Response(503, json={"error": "busy"})
    gw._client = _transport(handler)

    found = asyncio.run(gw.discover_accounts(persist=True))
    assert found["known"] is False, found
    assert "K_2" in found["uncertain"], found
    assert gw._grouping_known is False


def test_a_key_that_cannot_call_a_model_is_not_capacity_for_it(
        tmp_path, monkeypatch):
    """The probe is per key: a model one key cannot call is served by the
    key that can, and never counted as spare capacity."""
    gw = _gw(tmp_path, monkeypatch, n=2)
    served = []

    async def handler(request):
        if request.url.path.endswith("/models"):
            ids = (["m1"] if request.url.host == "k1.local"
                   else ["m1", "m2"])
            return httpx.Response(200, json={"data": [{"id": i} for i in ids]})
        served.append((request.url.host, json.loads(request.content)["model"]))
        return _ok()
    gw._client = _transport(handler)

    asyncio.run(gw.probe_models())
    assert gw.model_ok(gw.cfg.providers[0], "m2") is False
    assert gw.model_ok(gw.cfg.providers[1], "m2") is True

    status, _h, _b = _call(gw, model="m2")
    assert status == 200
    assert served == [("k2.local", "m2")], served


def test_a_404_on_a_model_refreshes_that_key_s_model_list(
        tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=2)
    served = []

    async def handler(request):
        host = request.url.host
        served.append(host)
        if host == "k1.local":
            return httpx.Response(404, json={
                "error": {"message": "model not found"}})
        return _ok()
    gw._client = _transport(handler)

    status, _h, _b = _call(gw)
    assert status == 200                     # the other key served it
    assert gw.model_ok(gw.cfg.providers[0], "m1") is False
    served.clear()
    assert _call(gw)[0] == 200
    assert "k1.local" not in served, served   # learned, not retried


def test_a_403_is_probed_before_a_key_is_benched_for_hours(
        tmp_path, monkeypatch):
    """A 401/403 can mean "this key may not call this model", not "dead key".
    The vendor is asked before anything is benched for hours."""
    gw = _gw(tmp_path, monkeypatch, n=2)
    served = []

    async def handler(request):
        host = request.url.host
        if request.url.path.endswith("/models"):
            ids = ["m1"] if host == "k1.local" else ["m1", "m2"]
            return httpx.Response(200, json={"data": [{"id": i} for i in ids]})
        served.append(host)
        if host == "k1.local":
            return httpx.Response(403, json={
                "error": {"message": "permission denied for this model"}})
        return _ok()
    gw._client = _transport(handler)

    status, _h, _b = _call(gw, model="m2")
    assert status == 200, served
    assert gw._down_until.get("k1", 0) == 0, "benched for hours on a 403"
    assert gw.model_ok(gw.cfg.providers[0], "m2") is False


def test_a_really_dead_key_is_benched(tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=2)

    async def handler(request):
        if request.url.host == "k1.local":
            return httpx.Response(401, json={"error": "bad key"})
        return _ok()
    gw._client = _transport(handler)

    status, _h, _b = _call(gw)
    assert status == 200                      # k2 served it
    assert gw._down_until.get("k1", 0) > time.time(), "dead key not benched"


def test_a_model_no_key_can_call_says_so_instead_of_waiting(
        tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=2)

    async def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m1"}]})
        return _ok()
    gw._client = _transport(handler)
    asyncio.run(gw.probe_models())
    with pytest.raises(UnknownModel) as err:
        _call(gw, model="m9")
    assert err.value.known == ["m1"], err.value.known


def test_no_key_value_reaches_a_status_a_body_or_the_stats(
        tmp_path, monkeypatch):
    """Keys stay in the process: entries are named, counts are numbers."""
    gw = _gw(tmp_path, monkeypatch, n=2)

    async def handler(request):
        return httpx.Response(429, headers={"Retry-After": "45"},
                              json={"error": "rate"})
    gw._client = _transport(handler)
    with pytest.raises(Busy) as err:
        _call(gw)
    snap = json.dumps(gw.snapshot())
    assert SECRET not in snap
    assert SECRET not in str(err.value)
    assert SECRET not in json.dumps(gw._down_reason)


# ---- the HTTP surface an instance points at ----

def test_an_openai_client_gets_a_completion_and_the_route_is_clean(
        tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=2)

    async def handler(request):
        assert request.headers["authorization"].startswith("Bearer ")
        return _ok("served")
    gw._client = _transport(handler)

    async def go():
        srv = Gateway(gw, host="127.0.0.1", port=0)
        await srv.start()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(
                    f"http://127.0.0.1:{srv.port}/v1/chat/completions",
                    json={"model": "m1",
                          "messages": [{"role": "user", "content": "hi"}]})
                assert r.status_code == 200, r.text
                assert r.json()["choices"][0]["message"]["content"] == "served"
                h = await c.get(f"http://127.0.0.1:{srv.port}/healthz")
                assert h.json()["ok"] is True
                s = await c.get(f"http://127.0.0.1:{srv.port}/stats")
                assert s.json()["accounts"]
        finally:
            await srv.stop()
    asyncio.run(go())


def test_everything_busy_is_a_429_with_the_wait_it_expects(
        tmp_path, monkeypatch):
    """The honest upstream report: no silence and no invented number. The
    Retry-After the client reads is the wait the gateway really has."""
    gw = _gw(tmp_path, monkeypatch, n=2)

    async def handler(request):
        return httpx.Response(429, headers={"Retry-After": "30"},
                              json={"error": "rate"})
    gw._client = _transport(handler)

    async def go():
        srv = Gateway(gw, host="127.0.0.1", port=0)
        await srv.start()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(
                    f"http://127.0.0.1:{srv.port}/v1/chat/completions",
                    json={"model": "m1",
                          "messages": [{"role": "user", "content": "hi"}]})
                assert r.status_code == 429, r.text
                ra = int(r.headers["retry-after"])
                assert 25 <= ra <= 31, ra
                err = r.json()["error"]
                assert err["code"] == "all_keys_busy"
                assert 25 <= err["retry_after"] <= 31, err
        finally:
            await srv.stop()
    asyncio.run(go())


def test_a_stream_is_passed_through(tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=1)

    async def handler(request):
        return httpx.Response(200, headers={
            "content-type": "text/event-stream"},
            stream=httpx.ByteStream(
                b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                b"data: [DONE]\n\n"))
    gw._client = _transport(handler)

    async def go():
        srv = Gateway(gw, host="127.0.0.1", port=0)
        await srv.start()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                async with c.stream(
                        "POST",
                        f"http://127.0.0.1:{srv.port}/v1/chat/completions",
                        json={"model": "m1", "stream": True,
                              "messages": [{"role": "user",
                                            "content": "hi"}]}) as r:
                    assert r.status_code == 200
                    body = b""
                    async for chunk in r.aiter_raw():
                        body += chunk
                assert b"[DONE]" in body, body
        finally:
            await srv.stop()
    asyncio.run(go())


def test_an_instance_token_is_required_when_set(tmp_path, monkeypatch):
    gw = _gw(tmp_path, monkeypatch, n=1)

    async def handler(request):
        return _ok()
    gw._client = _transport(handler)

    async def go():
        srv = Gateway(gw, host="127.0.0.1", port=0, token="t0ken")
        await srv.start()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                url = f"http://127.0.0.1:{srv.port}/v1/chat/completions"
                payload = {"model": "m1",
                           "messages": [{"role": "user", "content": "hi"}]}
                r = await c.post(url, json=payload)
                assert r.status_code == 401
                r = await c.post(url, json=payload,
                                 headers={"authorization": "Bearer t0ken"})
                assert r.status_code == 200, r.text
        finally:
            await srv.stop()
    asyncio.run(go())
