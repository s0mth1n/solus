"""A price per model, so a USD cap can see what a call costs (row 86).

Ported from zeroclaw, read 12-17 at 6b22800: the catalog and its per-dimension
precedence in crates/zeroclaw-providers/src/pricing.rs, the merge in
crates/zeroclaw-runtime/src/agent/cost.rs. The mechanism, not their rate
sheet: a configured price wins per dimension, the catalog fills only the
dimensions the config left out, a rate that is not sane is not a rate, and a
failed refresh keeps yesterday's prices rather than going blind.

What was wrong before: usage.cost_of read provider.price_in/price_out, which
nobody sets for a free endpoint, so every call to an unpriced route cost 0 and
blind_providers listed it - the cap could not see the spend it was capping.
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

from solus import pricing, usage  # noqa: E402
from solus.config import Config, Provider  # noqa: E402


@pytest.fixture(autouse=True)
def clean_catalog():
    before = pricing.current()
    pricing.set_snapshot({})
    yield
    pricing.set_snapshot(before)


def _catalog():
    return {
        "nvidia": {
            "nemotron-3.5-lightning": pricing.Rates(input=0.10, output=0.20),
        },
        "openrouter": {
            "vendor/some-model": pricing.Rates(input=1.0, output=2.0,
                                               cached_input=0.25),
        },
    }


def _prov(name="nvidia", model="nemotron-3.5-lightning", **kw):
    return Provider(name=name, base_url="https://x.example/v1",
                    api_key_env="K", model=model, **kw)


def test_a_model_is_priced_from_the_catalog_by_its_id():
    pricing.set_snapshot(_catalog())
    cost = usage.cost_of(_prov(), 1_000_000, 1_000_000)
    assert cost == pytest.approx(0.30)


def test_a_model_id_is_tried_by_its_path_suffix():
    """A gateway lists the vendor prefix, the catalog keys the bare model."""
    pricing.set_snapshot(_catalog())
    assert usage.cost_of(_prov(model="nvidia/nemotron-3.5-lightning"),
                         1_000_000, 0) == pytest.approx(0.10)


def test_the_config_wins_per_dimension_and_the_catalog_fills_the_rest():
    pricing.set_snapshot(_catalog())
    p = _prov(price_in=5.0)          # config knows input, not output
    r = usage.rates_of(p)
    assert r.input == 5.0            # config wins
    assert r.output == 0.20          # catalog fills only the gap


def test_a_configured_price_is_never_overridden_by_the_catalog():
    pricing.set_snapshot(_catalog())
    r = usage.rates_of(_prov(price_in=7.0, price_out=9.0))
    assert (r.input, r.output) == (7.0, 9.0)


def test_an_insane_rate_is_not_a_rate():
    for bad in (-1, float("inf"), float("nan"), 10_000, "0.1", True, None):
        assert pricing.sane(bad) is None, bad
    assert pricing.sane(0) == 0.0
    assert pricing.sane(0.25) == 0.25


def test_parse_keeps_only_models_with_a_sane_cost():
    payload = {"nvidia": {"models": {
        "priced": {"cost": {"input": 0.1, "output": 0.2}},
        "free": {"cost": {"input": 0, "output": 0}},
        "no-cost": {"id": "x"},
        "insane": {"cost": {"input": -5, "output": 1e9}},
    }}}
    cat = pricing.parse_catalog(payload)
    assert set(cat["nvidia"]) == {"priced", "free"}
    assert cat["nvidia"]["free"] == pricing.Rates(input=0.0, output=0.0)


def test_a_route_marked_free_is_never_priced_from_the_catalog(tmp_path):
    """The one that matters: a free model whose id the catalog knows.

    Without the override this route would be billed at the catalog's rate,
    show a cost that is not real, and the USD cap would pause work that costs
    him nothing - a false cost that stops his agent is worse than a missing
    one.
    """
    pricing.set_snapshot(_catalog())
    p = _prov(price_from_catalog=False)     # id the catalog knows: 0.10/0.20
    assert usage.cost_of(p, 1_000_000, 1_000_000) == 0.0
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[p], data_dir=str(tmp_path))
    os.environ["K"] = "x"
    assert usage.blind_providers(cfg) == []   # free is not blind


def test_a_free_route_is_named_as_his_choice_not_as_unknown(tmp_path):
    """The three states must not print as one.

    A route marked `price_from_catalog: false` is priced at zero because he
    said so. Reporting it as unpriced, or leaving it out entirely, is the
    sentence that would send him looking for a price that does not exist.
    """
    from solus.store import Store
    pricing.set_snapshot(_catalog())
    os.environ["K"] = "x"
    free = _prov(name="nim-free", price_from_catalog=False)
    unknown = _prov(name="mystery", model="a-model-nobody-prices")
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[free, unknown], data_dir=str(tmp_path))
    assert usage.free_by_config(cfg) == ["nim-free"]
    assert usage.blind_providers(cfg) == ["mystery"]
    line = usage.report(Store(str(tmp_path)), cfg)
    assert "Free by your config: nim-free" in line
    assert "No usage reported by: mystery" in line
    # the free route is not described as unpriced anywhere
    assert "nim-free" not in line.split("Free by your config")[0]


def test_the_override_defaults_to_consulting_the_catalog():
    assert _prov().price_from_catalog is True
    pricing.set_snapshot(_catalog())
    assert usage.cost_of(_prov(), 1_000_000, 0) == pytest.approx(0.10)


def test_a_catalog_priced_provider_is_not_blind_to_the_cap(tmp_path):
    pricing.set_snapshot(_catalog())
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[_prov()], data_dir=str(tmp_path))
    os.environ["K"] = "x"
    assert usage.blind_providers(cfg) == []


def test_an_unpriced_provider_is_still_blind(tmp_path):
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[_prov(name="mystery", model="unknown-model")],
                 data_dir=str(tmp_path))
    os.environ["K"] = "x"
    assert usage.blind_providers(cfg) == ["mystery"]


def test_a_call_whose_output_has_no_rate_is_counted_unpriced(tmp_path):
    """Half a price is not a price: the flag is per dimension now."""
    from solus.store import Store
    pricing.set_snapshot({"nvidia": {
        "half": pricing.Rates(input=1.0)}})
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[_prov(model="half")], data_dir=str(tmp_path))
    store = Store(cfg.data_dir)
    store.db.executescript("") if False else None
    usage.record(store, cfg.providers[0], 1000, 1000)
    row = store.db.execute(
        "SELECT unpriced, cost FROM usage").fetchone()
    assert row["unpriced"] == 1
    assert row["cost"] == pytest.approx(0.001)


def test_a_failed_fetch_keeps_the_prices_it_had(tmp_path):
    pricing.set_snapshot(_catalog())

    async def boom(url, **kw):
        raise RuntimeError("no network")

    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(tmp_path))
    asyncio.run(pricing.refresh(cfg, getter=boom))
    assert pricing.current() == _catalog()


def test_the_fetch_goes_through_the_guarded_path_with_a_size_cap(tmp_path):
    """One fetch, one egress record, and a body capped while it is read."""
    seen = {}

    class Resp:
        status_code = 200
        content = json.dumps({"nvidia": {"models": {
            "m": {"cost": {"input": 1.0, "output": 2.0}}}}}).encode()

    async def getter(url, **kw):
        seen.update(kw, url=url)
        return Resp()

    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(tmp_path))
    pricing.set_snapshot({})
    out = asyncio.run(pricing.refresh(cfg, getter=getter))
    assert seen["url"] == pricing.CATALOG_URL
    assert seen["max_bytes"] == pricing.MAX_BODY
    assert out["nvidia"]["m"].output == 2.0


def test_an_over_size_body_is_a_refusal_not_a_price(tmp_path):
    """guarded_get refuses past the cap; the catalog keeps what it had."""
    from solus import egress

    pricing.set_snapshot(_catalog())

    async def too_big(url, **kw):
        raise egress.EgressRefused("the body is larger than N bytes",
                                   "size")

    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(tmp_path))
    asyncio.run(pricing.refresh(cfg, getter=too_big))
    assert pricing.current() == _catalog()


def test_a_body_over_the_cap_is_refused_while_it_is_read(monkeypatch):
    """The cap is in egress, so this drives egress itself.

    Reading first and checking the length after would already have paid the
    memory, which is the spike the cap exists to prevent on a one-core box.
    """
    import httpx

    from solus import egress

    monkeypatch.setattr(egress, "check_addresses",
                        lambda url, allowed=None: (None, "models.dev", None,
                                                   ["93.184.216.34"]))
    monkeypatch.setattr(egress, "resolve_addresses",
                        lambda host, declared=None: (["93.184.216.34"], None))
    big = httpx.MockTransport(
        lambda req: httpx.Response(200, content=b"x" * 5000))
    monkeypatch.setattr(egress, "_pinned_transport", lambda host, pin: big)
    with pytest.raises(egress.EgressRefused):
        asyncio.run(egress.guarded_get("https://models.dev/api.json",
                                       max_bytes=1000))
    small = httpx.MockTransport(
        lambda req: httpx.Response(200, content=b"x" * 10))
    monkeypatch.setattr(egress, "_pinned_transport", lambda host, pin: small)
    r = asyncio.run(egress.guarded_get("https://models.dev/api.json",
                                       max_bytes=1000))
    assert r.content == b"x" * 10


def test_the_catalog_is_read_back_from_disk_without_a_fetch(tmp_path):
    pricing.set_snapshot(_catalog())
    pricing.save(str(tmp_path), _catalog())
    pricing.set_snapshot({})
    back = pricing.load(str(tmp_path))
    assert back["nvidia"]["nemotron-3.5-lightning"].output == 0.20


def test_an_expired_cache_is_not_read(tmp_path):
    pricing.set_snapshot(_catalog())
    pricing.save(str(tmp_path), _catalog())
    path = os.path.join(str(tmp_path), pricing.CACHE_NAME)
    with open(path, encoding="utf-8") as f:
        blob = json.load(f)
    blob["fetched_at"] = 0
    with open(path, "w", encoding="utf-8") as f:
        json.dump(blob, f)
    pricing.set_snapshot({})
    assert pricing.load(str(tmp_path)) == {}


def test_the_real_default_getter_is_the_guarded_one_and_records(tmp_path,
                                                                monkeypatch):
    """The record line, not the call: only solus/egress.py writes one.

    Found by the network lane on 12-18. Every other test in this file injects
    a getter, so swapping refresh's default for a plain httpx.AsyncClient left
    the file green - measured, 39 passed with the swap. The property the row
    claims is that the fetch is visible to the record, so this drives refresh
    with no getter and asserts the line.
    """
    import httpx

    from solus import egress

    monkeypatch.setattr(egress, "check_addresses",
                        lambda url, allowed=None: (None, "models.dev", None,
                                                   ["93.184.216.34"]))
    monkeypatch.setattr(egress, "resolve_addresses",
                        lambda host, declared=None: (["93.184.216.34"], None))
    body = json.dumps({"nvidia": {"models": {
        "m": {"cost": {"input": 1.0, "output": 2.0}}}}}).encode()
    monkeypatch.setattr(
        egress, "_pinned_transport",
        lambda host, pin: httpx.MockTransport(
            lambda req: httpx.Response(200, content=body)))
    egress.configure_log(str(tmp_path))
    egress.reset()

    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(tmp_path))
    asyncio.run(pricing.refresh(cfg))

    recs = egress.records()
    assert any(r["url"] == pricing.CATALOG_URL and r["verdict"] == "allowed"
               for r in recs), recs
    with open(tmp_path / "egress.jsonl", encoding="utf-8") as f:
        lines = [json.loads(l) for l in f if l.strip()]
    assert any(r["url"] == pricing.CATALOG_URL for r in lines), lines
    assert pricing.current(), "the fetch completed, so the snapshot is not empty"
