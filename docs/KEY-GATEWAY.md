# The key gateway: one owner for the model keys

`backend/solus/gateway.py`. An OpenAI-compatible surface in front of the
NIM keys, so every instance (the VPS, a test box, a second agent) points at
one pool instead of each burning its own copy of the same ceiling.

## Why it exists

Four keys lived in the config as four chain entries. Each process counted
its own quota, kept its own cooldowns and learned its own pace, so:

* two instances each believed they had the whole 40 RPM per account, and the
  second one's 429s were invisible to the first;
* a key that cannot call a model was still counted as capacity for it;
* a turn could end in "rate limited" while a key with room sat idle, because
  nothing outside that one process knew the key existed.

## What it does

One process owns the keys. It answers `POST /v1/chat/completions` (streaming
and not) and `GET /v1/models`, so an instance points its provider's
`base_url` at it and needs no code change.

The routing is not a second router: `KeyGateway` subclasses `solus.llm.LLM`
and reuses the pool the client already carries - `_available()` (enabled,
has a key, not cooling), `_fail()` (the escalating cooldown, where the
server's `Retry-After` wins), `_learn_429()`/`_learn_ok()` (the learned
pace), `_headroom()` (who has room), `_others_can_serve()` (the last-key
rule). It adds only what a shared surface needs:

| Rule | Where it lives |
| --- | --- |
| Selection is per key **and** per model: a key that cannot call a model is not capacity for it. The model list per key comes from `GET {base_url}/models` at start, and is refreshed when a key answers 404/403 for a model. | `probe_models()`, `model_ok()`, `note_model_missing()` |
| A 429 honours the server's own `Retry-After`, cools **that** key for it, and serves the same request from the next eligible key. A cooling key is never retried. | `forward()`, `stream()`, `LLM._fail()` |
| The **last eligible key is never benched**: it is retried in place for the wait it named (up to 20s), and a longer wait is reported instead of slept through. | `forward()` in-place branch |
| Capacity is counted **per account**, not per key: two keys on one account are one 40 RPM / 10,000 RPD ceiling. | `acct_wait()`, `_acct_pace()` |
| Everything busy answers with the wait it actually expects: `429` with `Retry-After`, and the same number in the JSON body the app reads. No silence, no invented number. | `_busy()`, `Gateway._complete()` |
| A wait of two seconds or less is served, not refused: a blink is not a rate limit. | `SERVE_SHORT_WAIT` |

Keys never leave the process. Nothing here logs, returns or commits a key
value: entries are named, the env var that holds a key is named, and the key
itself only ever goes into an `Authorization` header.

## Turning it on

```yaml
gateway:
  enabled: true
  host: 127.0.0.1        # loopback: the instances on this box reach it here
  port: 8788
  token_env: SOLUS_GATEWAY_TOKEN   # optional bearer the instances send
  probe: true            # ask each key which models it can call at start
  account_rpm: 40        # the published per-ACCOUNT ceiling
  account_rpd: 10000
```

Run it inside the agent (it becomes one of the agent's loops when
`gateway.enabled` is true), or on its own:

```bash
cd backend && python3 -m solus.gateway --config config.yaml --port 8788
```

It prints one line and then serves:

```
key gateway on http://127.0.0.1:8788 (4 keys, 2 accounts)
```

## Pointing an instance at it

In the instance's `config.yaml`, the gateway is just another
OpenAI-compatible provider - that is the whole point:

```yaml
providers:
  - name: nim-gateway
    base_url: http://127.0.0.1:8788/v1
    api_key_env: SOLUS_GATEWAY_TOKEN   # the gateway's own token, if set
    keyless: true                      # set when the gateway has no token
    model: nvidia/nemotron-3.5-lightning-30b-a3b
    context: 131072
    timeout: 120
    first_byte_timeout: 18
```

Nothing else changes: the client's own chain, cooldowns and honest-wait
reporting all still work, they just see one entry. When the gateway answers
429, its `Retry-After` is the number the client carries into the turn, so
the app says the real wait.

Two things worth knowing:

* **Keep the keys in the gateway's process only.** An instance that also
  holds the raw keys is a second owner again; give it the gateway entry and
  nothing else.
* **One process per key set.** The pool's state (cooldowns, learned pace,
  per-account counters) lives in the gateway process. Two gateways on the
  same keys are two owners.

## Account identity

Which account a key belongs to cannot be probed: the vendor serves the same
model catalogue to every key, so identical model lists prove nothing. The
config is the source of truth - a provider's `account:` names the ceiling it
shares:

```yaml
providers:
  - name: nim-a1
    base_url: https://integrate.api.nvidia.com/v1
    api_key_env: NIM_KEY_1
    account: nim-personal      # same account as nim-a2: ONE ceiling
    model: nvidia/nemotron-3.5-lightning-30b-a3b
  - name: nim-a2
    api_key_env: NIM_KEY_2
    account: nim-personal
    model: nvidia/nemotron-3.5-lightning-30b-a3b
  - name: nim-b1
    api_key_env: NIM_KEY_3
    account: nim-second        # a different account: its own ceiling
    model: nvidia/nemotron-3.5-lightning-30b-a3b
```

`api_key_envs: [A, B, C]` on one entry still makes one entry per key; add
`account:` there and every key of that entry shares the named account.

A wrong grouping shows up in the smoke test below: two "accounts" that are
really one hit 429 together at about 40 requests a minute.

## The smoke test

`backend/scripts/key_smoke.py` runs the pool the way the app will, at a
pace you choose, against the real keys, and prints what it measured:

```bash
cd backend
NIM_KEY_1=... NIM_KEY_2=... NIM_KEY_3=... NIM_KEY_4=... \
python3 scripts/key_smoke.py \
    --keys-env NIM_KEY_1,NIM_KEY_2,NIM_KEY_3,NIM_KEY_4 \
    --accounts nim-personal,nim-personal,nim-second,nim-second \
    --seconds 75 --rpm 40
```

It reports: requests attempted, served, refused-all-busy, failed; the
requests per minute actually achieved against the target; upstream 429s and
rotations; the work spread per key; each account's used/limit; the waits the
pool named; p50/max latency; and one end-to-end HTTP completion plus one
streaming completion through the surface. Exit code 0 when everything was
served.

The keys are read from the environment by name and never printed.

## Measured against the real keys (2026-12-16)

Four NIM keys, `nvidia/nemotron-3.5-lightning-30b-a3b`, paced through
`scripts/key_smoke.py`:

| | |
| --- | --- |
| keys / declared accounts | 4 / 4 (grouping not yet measured, so the conservative cap applied) |
| probe | 33 models known per key |
| requested | 36 at a 40 rpm target |
| served | 36 (0 refused, 0 failed) |
| requests per minute achieved | **41.0** against a 40 target |
| upstream 429s | **0** |
| spread | k1 15, k2 12, k3 10, k4 0 (the pool cap was reached before k4 was needed) |
| latency | p50 0.21 s, max 1.85 s |
| HTTP surface | one normal completion 200, one streaming completion 200 (1101 bytes of SSE) |

Two operational numbers worth knowing:

* With the grouping unmeasured the pool caps itself at one account's ceiling
  (40 rpm total), which is what the run above shows: it cannot overrun, and
  it leaves capacity unused until the grouping is measured. That is the
  intended trade.
* `python3 -m solus.gateway --config config.yaml --discover` costs about one
  ceiling of tiny requests per unknown account plus one cooldown between
  accounts. For four keys that is over two minutes: it did not finish inside
  a 110-second window, so run it on its own with a generous timeout. It then
  writes `<data_dir>/gateway_accounts.json` and every later start reuses it.

## Tests

`backend/tests/test_key_gateway.py` (14 tests) covers: rotation across the
keys, a 429 honouring `Retry-After` and the same request landing elsewhere,
the cooling key staying quiet, the last eligible key retried in place, a long
wait on a lone key answered as a 429 with the real number, same-account
collapse (and the same shape on separate accounts serving), per-key model
learning from the probe and from a 404, a model no key can call, no key
value in a body/status/stats, the HTTP route, the honest 429, SSE
passthrough, and the instance token.
