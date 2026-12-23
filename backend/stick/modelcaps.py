"""Per-model capability probing (pass 13.2).

The config `vision:` flag says what the owner wrote down when the
config was edited; models gain image input after that. The public
OpenRouter model list (no key needed) carries input modalities per
model id, so a weekly best-effort probe is cached in kv and consulted
for photo routing: a model the probe sees as vision-capable serves
photos even when its config flag was never set. The config flag still
wins when set - the probe can lag or miss a self-hosted endpoint, the
owner's word does not.

Native-search detection is NOT here on purpose: nothing in the code
consumes a per-model native-search capability today (web search runs
through the keyless chain), so there is no table to feed yet.
"""
import json
import time

URL = "https://openrouter.ai/api/v1/models"
TTL_S = 7 * 86400          # capabilities drift slowly; weekly is enough
_KV = "model_caps"

# The hand-coded floor: ids the probe can never see (not listed on
# OpenRouter) and must hold with no network at all.
FLOOR = {
    # NIM-hosted vision fallback (the config's nim-vision entry)
    "nvidia/nemotron-3.5-super-vl-120b-a12b": {"vision": True},
}


def _read(store) -> dict:
    try:
        raw = json.loads(store.kv_get(_KV, "{}") or "{}")
    except (ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return raw


def cached(store) -> dict:
    """The probed table, or {} when missing or older than the TTL."""
    raw = _read(store)
    if time.time() - float(raw.get("ts") or 0) > TTL_S:
        return {}
    models = raw.get("models")
    return models if isinstance(models, dict) else {}


def stale(store) -> bool:
    return not cached(store)


async def refresh(store, client) -> int:
    """Fetch the public model list and cache capabilities. Returns the
    number of models recorded; raises on any fetch/parse trouble (the
    caller treats probing as best-effort)."""
    r = await client.get(URL, timeout=15)
    r.raise_for_status()
    models = {}
    for m in (r.json() or {}).get("data") or []:
        mid = m.get("id")
        if not mid:
            continue
        arch = m.get("architecture") or {}
        mods = arch.get("input_modalities") or []
        params = m.get("supported_parameters") or []
        models[mid] = {"vision": "image" in mods,
                       "tools": "tools" in params}
    store.kv_set(_KV, json.dumps({"ts": time.time(), "models": models}))
    return len(models)


def vision(store, model: str):
    """Probed vision capability: True/False, or None when unknown (no
    fresh cache, unlisted id), leaving the call to the config flag."""
    if not model:
        return None
    table = cached(store)
    for key in (model, model.split(":")[0]):   # :free etc. share modalities
        if key in table:
            return bool(table[key].get("vision"))
    if model in FLOOR:
        return bool(FLOOR[model].get("vision"))
    return None
