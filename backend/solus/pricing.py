"""Per-model prices, when the config does not name them.

Ported from zeroclaw, read 12-17 at 6b22800: `crates/zeroclaw-providers/src/
pricing.rs` (the catalog, `ModelRates`, `model_id_candidates`, `lookup`) and
`crates/zeroclaw-runtime/src/agent/cost.rs` (`build_model_provider_pricing`,
`apply_rate_sheet_pricing`, `resolve_rates_opt`, `merge_config_and_live_rates`,
`normalized_rates`). The mechanism, not their rate sheet: a price is resolved
per dimension from the most specific source that has one, a configured price
always wins over the catalog, and a rate that is not sane is not a rate.

Why this exists: `usage.cost_of` reads `provider.price_in` / `price_out`, which
nobody sets for a free endpoint, so every call to an unpriced provider costs 0
and a USD cap cannot see it. Their catalog prices a model by its id, so the cap
counts something real without the owner hand-pricing every route.

The catalog is models.dev's public list (the one zeroclaw falls back to in
`models_dev.rs`), fetched once and cached on disk. A fetch that fails keeps the
previous snapshot rather than regressing good prices to empty, which is their
rule and the right one: stale prices beat no prices.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass
from typing import Optional

CATALOG_URL = "https://models.dev/api.json"
CACHE_NAME = "pricing-catalog.json"
CACHE_TTL = 24 * 3600          # a day: prices move, but not hourly
MAX_RATE = 1000.0              # USD per 1M tokens; above this it is not a price
FETCH_TIMEOUT = 10.0
# The real api.json was 7,027,010 bytes on 12-17, so 16 MiB is a little over
# twice today's file: room for the catalog to grow, and a hard stop well below
# what a one-core box can afford to hold in a background task at boot.
MAX_BODY = 16 * 1024 * 1024


@dataclass(frozen=True)
class Rates:
    """USD per 1,000,000 tokens, one field per token-bearing dimension.

    None means "nobody told us", which is a different fact from 0.0 ("free"):
    only the first leaves a call unpriced, and the cap has to be able to say
    which one it is looking at.
    """
    input: Optional[float] = None
    output: Optional[float] = None
    cached_input: Optional[float] = None
    cache_write: Optional[float] = None

    def is_empty(self) -> bool:
        return (self.input is None and self.output is None
                and self.cached_input is None and self.cache_write is None)

    def or_(self, fallback: "Rates") -> "Rates":
        """Per-dimension precedence: self wins, fallback fills the gaps.

        A configured 0.0 is a real rate and is never overridden - the free
        tier stays free instead of being repriced by the catalog.
        """
        return Rates(
            input=self.input if self.input is not None else fallback.input,
            output=self.output if self.output is not None else fallback.output,
            cached_input=(self.cached_input if self.cached_input is not None
                          else fallback.cached_input),
            cache_write=(self.cache_write if self.cache_write is not None
                         else fallback.cache_write))


def sane(rate) -> Optional[float]:
    """A rate we are willing to bill with, or None.

    Same test as the config's own price validation and as zeroclaw's
    `is_sane_usd_rate`: a finite number, 0 or more, and not so large that it
    can only be a unit error (their cost path records an extreme rate as
    unpriced instead of overflowing the total).
    """
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        return None
    if not math.isfinite(rate) or rate < 0 or rate > MAX_RATE:
        return None
    return float(rate)


def candidates(model: str) -> list:
    """Model-id forms to try, most specific first.

    The id verbatim, then the path suffix: a gateway lists
    "nvidia/nemotron-3.5-lightning" while the catalog keys the same model
    "nemotron-3.5-lightning". This is zeroclaw's `model_id_candidates`, and
    it is the single owner of that policy here too.
    """
    model = str(model or "")
    out = [model]
    if "/" in model:
        suffix = model.rsplit("/", 1)[1]
        if suffix and suffix != model:
            out.append(suffix)
    return [m for m in out if m]


# ---- the snapshot ----

_SNAPSHOT: dict = {}           # provider -> model -> Rates
_LOADED_FROM = ""


def current() -> dict:
    return _SNAPSHOT


def set_snapshot(catalog: dict, source: str = "") -> None:
    global _SNAPSHOT, _LOADED_FROM
    _SNAPSHOT = catalog or {}
    _LOADED_FROM = source


def source() -> str:
    return _LOADED_FROM


def parse_catalog(payload) -> dict:
    """models.dev's api.json, in the shape the lookup wants.

    Their file is provider -> {"models": {id -> {"cost": {...}}}} with the
    cost in USD per 1M tokens already, so no conversion. A model with no cost
    block, or one whose every rate is insane, is left out rather than stored
    as free: "no price" and "free" are different facts.
    """
    out: dict = {}
    if not isinstance(payload, dict):
        return out
    for prov_key, entry in payload.items():
        models = (entry or {}).get("models") if isinstance(entry, dict) else None
        if not isinstance(models, dict):
            continue
        for model_id, m in models.items():
            cost = (m or {}).get("cost") if isinstance(m, dict) else None
            if not isinstance(cost, dict):
                continue
            rates = Rates(
                input=sane(cost.get("input")),
                output=sane(cost.get("output")),
                cached_input=sane(cost.get("cache_read")),
                cache_write=sane(cost.get("cache_write")))
            if rates.is_empty():
                continue
            out.setdefault(str(prov_key), {})[str(model_id)] = rates
    return out


def lookup(catalog: dict, provider_ref: str, model: str) -> Rates:
    """The catalog's price for this provider and model, or empty.

    The provider key is tried exactly, then as its family before the dot:
    our entries are named for the route ("nim-fast"), while the catalog keys
    the vendor ("nvidia"). Model ids are tried through `candidates`.
    """
    if not catalog:
        return Rates()
    keys = [str(provider_ref or "")]
    if "." in keys[0]:
        keys.append(keys[0].split(".", 1)[0])
    for key in keys:
        models = catalog.get(key)
        if not models:
            continue
        for cand in candidates(model):
            hit = models.get(cand)
            if hit is not None:
                return hit
    return Rates()


def cached_rates(provider) -> Rates:
    """What the catalog says this provider's model costs, if anything."""
    name = str(getattr(provider, "name", "") or "")
    model = str(getattr(provider, "model", "") or "")
    if not (name and model):
        return Rates()
    return lookup(_SNAPSHOT, name, model)


def config_rates(provider) -> Rates:
    """What the config says, dimension by dimension.

    `price_in`/`price_out` are floats defaulting to 0, so a config that never
    named a price and a config that named 0 are the same value here; 0 is
    read as unset so the catalog can fill it, and the result is the same
    number when the model really is free.
    """
    pin = sane(getattr(provider, "price_in", 0) or 0)
    pout = sane(getattr(provider, "price_out", 0) or 0)
    return Rates(input=pin or None, output=pout or None)


def resolved(provider) -> Rates:
    """The rates to bill this provider's next call with.

    Config first, catalog filling only what the config left out - zeroclaw's
    `merge_config_and_live_rates`, per dimension rather than whole.

    `price_from_catalog: false` on a provider turns the catalog off for that
    route alone and reads the config's 0 as the price: the route is free, and
    pricing it from the catalog would invent a cost that parks work which
    costs the owner nothing.
    """
    cfg = config_rates(provider)
    if not getattr(provider, "price_from_catalog", True):
        return Rates(input=cfg.input or 0.0, output=cfg.output or 0.0)
    return cfg.or_(cached_rates(provider))


def priced(provider) -> bool:
    """Does anything know what this call costs?"""
    return not resolved(provider).is_empty()


# ---- the fetch ----

def _cache_path(data_dir: str) -> str:
    return os.path.join(str(data_dir or "."), CACHE_NAME)


def load(data_dir: str) -> dict:
    """Read the on-disk catalog, if it is there and not stale."""
    path = _cache_path(data_dir)
    try:
        with open(path, encoding="utf-8") as f:
            blob = json.load(f)
        if time.time() - float(blob.get("fetched_at") or 0) > CACHE_TTL:
            return {}
        catalog = blob.get("catalog") or {}
        if isinstance(catalog, dict):
            set_snapshot({k: {m: Rates(**v) for m, v in models.items()}
                          for k, models in catalog.items()},
                         source=path)
            return _SNAPSHOT
    except (OSError, ValueError, TypeError):
        pass
    return {}


def save(data_dir: str, catalog: dict) -> None:
    path = _cache_path(data_dir)
    blob = {"fetched_at": time.time(), "catalog": {
        prov: {model: {"input": r.input, "output": r.output,
                       "cached_input": r.cached_input,
                       "cache_write": r.cache_write}
               for model, r in models.items()}
        for prov, models in (catalog or {}).items()}}
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(blob, f)
        os.replace(tmp, path)
    except OSError:
        pass


async def refresh(cfg, getter=None) -> dict:
    """Fetch the catalog once and keep it. Never raises into a turn.

    The fetch goes through `egress.guarded_get`, so it writes the durable
    egress record like every other outbound request and its body is capped
    while it is read (`MAX_BODY`) rather than after: a 200 from a host we do
    not control must not be able to hand a one-core box a body sized by
    someone else.

    A failed fetch keeps the previous snapshot: prices that are a day old are
    better than a cap that cannot see any spend, and a refresh that emptied
    the catalog on one bad night would make the cap blind again.
    """
    try:
        if getter is None:
            from . import egress
            getter = egress.guarded_get
        r = await getter(CATALOG_URL, timeout=FETCH_TIMEOUT,
                         max_bytes=MAX_BODY)
        if r.status_code != 200:
            return current()
        catalog = parse_catalog(json.loads(r.content))
        if catalog:
            set_snapshot(catalog, source=CATALOG_URL)
            save(getattr(cfg, "data_dir", "."), catalog)
        return current()
    except Exception:
        return current()
