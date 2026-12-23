"""Row 82: the provider chain cools a failing entry and fails over.

The row claims a chain of providers where a failure is classified by kind, a
rate-limited entry sits out a cooldown while the next ready entry takes the
turn, the server's Retry-After decides that cooldown when it sends one, the
ladder decides it when it does not, and a permanent 4xx is neither retried
nor benched. Before this file the row named one test, and that test set
`_down_until` by hand: nothing drove a real 429 through `chat()` and looked at
what the chain did with it.

Every test here goes through `LLM.chat()` with an httpx MockTransport, so
what is asserted is the chain's behaviour on the wire: which entry was
called, how many times, and what the cooldown table says afterwards. The key
pool (several keys under one model, and its restart survival) is row 89 and
is not pinned here; the two entries below are different models on different
hosts, which is the chain, not the pool.
"""
import asyncio
import os
import time

import httpx

from stick.config import Config, Provider
from stick.llm import LLM

MSG = [{"role": "user", "content": "hi"}]


def _prov(i, **kw):
    return Provider(name=f"p{i}", base_url=f"http://p{i}.test/v1",
                    api_key_env=f"K_R82_{i}", model=f"m{i}", **kw)


def _ok(text):
    body = {"choices": [{"message": {"content": text},
                         "finish_reason": "stop"}],
            "usage": {"total_tokens": 5}}
    return lambda req: httpx.Response(200, json=body)


def _status(code, headers=None, body=None):
    return lambda req: httpx.Response(
        code, headers=headers or {},
        json=body or {"error": {"message": f"status {code}"}})


def _llm(tmp_path, handlers):
    """An LLM over len(handlers) entries; handlers[i] answers entry p<i>.
    Returns (llm, hits) where hits counts the calls each entry received."""
    for i in range(len(handlers)):
        os.environ[f"K_R82_{i}"] = "k"
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[_prov(i) for i in range(len(handlers))],
                 data_dir=str(tmp_path))
    llm = LLM(cfg)
    hits = {f"p{i}": 0 for i in range(len(handlers))}

    def route(req):
        i = int(req.url.host[1])
        hits[f"p{i}"] += 1
        return handlers[i](req)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(route))
    return llm, hits


def _left(llm, name):
    return llm._down_until.get(name, 0) - time.time()


def test_a_429_cools_that_entry_and_the_next_ready_one_serves(tmp_path):
    """A 429 with Retry-After on the first entry: the turn lands on the
    second entry, the first is called once (no in-place retry while another
    entry is ready), and the first sits out exactly what the server asked
    for. 45s is below the ladder's 60s first rung on purpose: a chain that
    ignored the header would bench for 60, and one that took the larger of
    the two would too, so only "the server's number wins" gives 45. The next
    turn does not call the cooling entry at all."""
    llm, hits = _llm(tmp_path, [_status(429, {"Retry-After": "45"}),
                                _ok("from p1")])
    out = asyncio.run(llm.chat(MSG))
    assert out["content"] == "from p1"
    assert llm.last_served == "p1"
    assert hits == {"p0": 1, "p1": 1}, hits
    left = _left(llm, "p0")
    assert 40 < left <= 45, left            # Retry-After, not the 60s rung
    assert [p.name for p in llm._available()] == ["p1"]
    states = {s["name"]: s["state"] for s in llm.provider_states()}
    assert states == {"p0": "cooldown", "p1": "ready"}

    out = asyncio.run(llm.chat(MSG))
    assert out["content"] == "from p1"
    assert hits == {"p0": 1, "p1": 2}, hits  # the cooling entry was skipped


def test_without_retry_after_the_cooldown_climbs_the_ladder(tmp_path,
                                                            monkeypatch):
    """No Retry-After: the cooldown comes from the ladder, first rung 60s,
    and a second 429 in a row (once the first cooldown is over) climbs to
    the 5-minute rung. The turn still lands on the next entry both times.

    The clock is moved past the first cooldown rather than the table being
    edited: a minute later the cooldown is over and both entries' buckets
    are full again, so the first entry is asked first, as it would be."""
    llm, hits = _llm(tmp_path, [_status(429), _ok("from p1")])
    out = asyncio.run(llm.chat(MSG))
    assert out["content"] == "from p1"
    assert hits == {"p0": 1, "p1": 1}, hits
    assert 55 < _left(llm, "p0") <= 60, _left(llm, "p0")

    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 61)
    assert [p.name for p in llm._available()] == ["p0", "p1"]
    out = asyncio.run(llm.chat(MSG))
    assert out["content"] == "from p1"
    assert hits == {"p0": 2, "p1": 2}, hits
    assert 295 < _left(llm, "p0") <= 300, _left(llm, "p0")


def test_a_permanent_4xx_is_not_retried_and_not_benched(tmp_path,
                                                         monkeypatch):
    """A 422 says the request is wrong, not the provider: the chain moves to
    the next entry at once, calls the refusing entry once, puts no cooldown
    on it and leaves the failure ladder alone, so the next turn asks it
    again. A 503 on the same entry is the contrast: it is retried in place
    once and then benched, which is what makes the 422 path a class of its
    own and not just a fast failure."""
    async def _no_sleep(_s):
        return None
    llm, hits = _llm(tmp_path, [_status(422), _ok("from p1")])
    out = asyncio.run(llm.chat(MSG))
    assert out["content"] == "from p1"
    assert hits == {"p0": 1, "p1": 1}, hits       # not retried
    assert _left(llm, "p0") <= 0                  # not benched
    assert "p0" not in llm._fails                 # the ladder never moved
    assert [p.name for p in llm._available()] == ["p0", "p1"]

    out = asyncio.run(llm.chat(MSG))
    assert hits == {"p0": 2, "p1": 2}, hits       # asked again next turn

    # the contrast: a transient 5xx is retried once, then cooled
    (tmp_path / "b").mkdir()
    llm2, hits2 = _llm(tmp_path / "b", [_status(503), _ok("from p1")])
    monkeypatch.setattr("stick.llm.asyncio.sleep", _no_sleep)
    out = asyncio.run(llm2.chat(MSG))
    assert out["content"] == "from p1"
    assert hits2 == {"p0": 2, "p1": 1}, hits2
    assert _left(llm2, "p0") > 0
