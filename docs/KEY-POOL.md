# The key pool

A rate limit on one key does not stop the box. Keys come from the config, the
pool walks them in order, and a key that keeps failing is set aside rather
than retried forever.

```yaml
providers:
  - name: nim
    base_url: https://integrate.api.nvidia.com/v1
    model: meta/llama-3.1-8b-instruct
    rpm: 35
    api_key_envs: [NVIDIA_API_KEY, NVIDIA_API_KEY_2]
```

That is one entry in the config and two keys in the pool: `nim` and `nim-k2`,
each its own quota account (unless he declares `account:` explicitly, in
which case the keys share one ceiling).

## What happens on a 429

1. the key that was rate limited goes on its own cooldown (its `Retry-After`
   when the server sends one), and the next key serves the call;
2. if the same key is rate limited `key_setaside_after` times (default 3), it
   is **set aside** for as long as its own limit runs (its `Retry-After`, or
   until its daily cap resets, or a minute when the provider says nothing),
   doubling with each further 429 but never past five minutes unless the
   provider's own window or daily cap is longer, rather than tried again
   every turn. There is no setting for this length: it comes from the
   provider (`LLM._count_429` in llm.py);
3. a success clears both the count and the set-aside, so a key that recovers
   comes straight back;
4. when nothing can serve, he gets one line with the count and the wait.

The defaults are in the config; both are his to change.

## The line, and nothing before it

Rotation is invisible: a call that lands on the second key looks like any
other call. He hears about the pool only when the whole pool is exhausted:

```
all providers unavailable, retry in 5s (every key is rate limited right now (2 keys set aside for 30 minutes); the next one is usable in about 25 minutes)
```

`LLM.pool_line()` builds that clause, and every "all providers down" path
carries it as its reason. It is one line, with the number of keys and the
wait in plain words, not "cooldown 1473s".

One exception: a key whose daily allowance is spent is said once, the moment
it happens (VISION rule 86). `LLM._count_429` records the event, and
`Stick._say_key_out` sends one line naming the key by its config name, when it
is back, which running jobs now run on which entry (or that they wait), and
nothing more until the next spent cap. A passing rate limit stays silent.

## A key that is rejected, or that spends the ladder

A key that is rejected (a bad or revoked key) or that has spent its whole
failure ladder four times running is **parked**, not cooled: it stops being a
candidate until the process restarts or he fixes it, and the reason is kept.
A parked key is what would otherwise quietly shrink the pool to the one key
that still answers.

## The report

```python
llm.key_report()      # "nim: 2 of 4 keys usable (nim-k3: cooling 45s; nim-k4: parked, bad API key)"
```

It groups entries by pool (the entry name without the `-kN` suffix), counts
what is usable, and names the reason each one that is out is out: cooling,
parked, or set aside for the stated time. It never holds or prints a key
value, only the config name of the entry. `doctor status` carries the same
line under `keys`.

## What it will not do

- **Never spends money.** The pool is made of the keys he put in the
  environment; there is no path here that adds a provider, buys credit or
  falls back to a paid service.
- **Never uses a provider he did not configure.** Entries come from the
  config, and an entry with no key in the environment is skipped before any
  call. Asserted in the tests: with two configured keys and one of them
  unset, only the configured one is ever called.

## A real run with two keys

From `scripts`-level tooling on this box, two keys in one pool, the first
returning 429:

```
1. two keys, the first one 429s
   keys asked: ['key-two'] -> reply: answered
   (the 429ed key is put on cooldown and the chain moves on)

2. one key that keeps being rate limited, set aside for a stated time
   429s on the key: {'nim': 2}
   set aside for: 30 minutes | rate limited 2 times in a row, set aside for 30 minutes

3. every key limited: the one line he gets
   all providers unavailable, retry in 5s (every key is rate limited right now (2 keys set aside for 30 minutes); the next one is usable in about 25 minutes)
```

## Tests

`backend/tests/test_key_pool.py`: the 429 on the first key moving to the
second and the call succeeding, the set-aside with its stated time and the
key not being tried while it holds, a success clearing both, the exhaustion
line naming the count and the wait and being the one the exception carries, a
single free key meaning no line at all, only configured providers ever called,
and the config expansion making one entry per key.

`tests/test_nim_key_pool.py` already proved the spread across a pool and the
cooldown; `tests/test_llm_stream.py` and `tests/test_llm_provider.py` cover
the retry behaviour this must not change.
