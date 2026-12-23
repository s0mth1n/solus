"""Key gateway: one process owns the model keys, every instance points here.

Why (12-16). Four NIM keys sat in the config as four chain entries, and each
instance counted its own quota and its own cooldowns: two instances each
burned their own copy of the same per-account ceiling, one instance's 429 was
invisible to the other, and a turn still ended in "rate limited" while a key
with room sat idle.

The audit that shaped the budgets (12-16, measured on the real code against a
mock enforcing 40 RPM per account): four keys on four separate accounts
sustained 157 RPM with zero 429s; four keys on ONE account got 54 RPM, 14
429s, every key's pace halved, three keys benched and five turn timeouts.
Four keys on one account were worth less than one key alone, because a 429
cascade punished each key in turn. So:

  * the budget belongs to the ACCOUNT, and a key is only a credential inside
    it. One 40 RPM / 10,000 RPD budget per account, whichever key spends it;
  * which keys share an account is measured, not assumed: the config cannot
    say it, and the vendor does not expose it (no rate headers, and every key
    gets the same model catalogue). A one-time burst exhausts one key and
    probes the rest; keys that 429 while it cools are one account. The
    grouping is cached;
  * a 429 cools the ACCOUNT for the window the server named and cuts the
    account's learned pace. Keys are not benched for it, so nothing cascades;
  * when the account budget is spent, that is one pool-wide wait with an
    honest number - not four keys each being punished.

What this is. An OpenAI-compatible surface (`POST /v1/chat/completions`,
`GET /v1/models`) in front of the keys; an instance points its provider's
`base_url` at it and needs no code change. The routing is not a second
router: `KeyGateway` subclasses `stick.llm.LLM` and reuses the pool the
client already carries - `_available()` (enabled, has a key, not cooling),
`_fail()` (the escalating cooldown, where the server's Retry-After wins),
`_headroom()` (who has room now), `_others_can_serve()` (the last-key rule) -
and adds the account budget, per-key model eligibility, the measured
grouping and the honest answer.

Keys never leave the process: nothing here logs, returns or commits a key
value. Entries are named, the env var that holds a key is named, and the key
itself only ever goes into an Authorization header.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import time

import httpx

from .config import Config, load as load_config
from .llm import LLM, _daily_cap_wait, _retry_after_secs

MAX_BODY = 16 * 1024 * 1024        # a request body bigger than this is refused
DEFAULT_ACCOUNT_RPM = 40           # the published per-account ceiling
DEFAULT_ACCOUNT_RPD = 10_000
SERVE_SHORT_WAIT = 2.0             # a wait this short is served, not refused
IN_PLACE_CAP = 20.0                # longest in-place retry on the last key
PACE_FLOOR_RPM = 2.0               # a 429 never cuts an account below this
PACE_DOWN = 0.5                    # one 429 halves the account's learned pace
PACE_UP = 1.25                     # a success streak eases it back up
PACE_UP_STREAK = 10
PACE_CUT_GAP_S = 30.0              # at most one cut per window
DISCOVER_BURST = 60                # most tiny requests one discovery may spend
_MISS_WORDS = ("not found", "no such model", "unknown model", "not available",
               "does not exist", "not supported", "permission", "access")


class Busy(Exception):
    """Nothing can serve now. `wait` is the honest number of seconds."""

    def __init__(self, wait: float, model: str = "", reason: str = ""):
        self.wait = max(float(wait), 0.0)
        self.model = model
        self.reason = reason
        super().__init__(f"all keys busy for {model or 'the pool'}, "
                         f"next free in {self.wait:.0f}s")


class UnknownModel(Exception):
    """No key can call this model, so no wait will fix it."""

    def __init__(self, model: str, known: list):
        self.model = model
        self.known = known
        super().__init__(f"no key can call {model}")


class _Account:
    """One vendor account: one budget, however many keys it has."""

    def __init__(self, name: str, rpm: int, rpd: int):
        self.name = name
        self.ceiling = float(rpm)      # the published/declared number
        self.rate = float(rpm)         # the learned number, never above ceiling
        self.rpd = rpd
        self.down_until = 0.0
        self.reqs: list = []           # request times in the last 60s
        self.day: list = []            # request times in the last 24h
        self.ok_streak = 0
        self.last_cut = 0.0
        self.served = 0
        self.limited = 0
        self.measured = False          # ceiling came from a burst, not config


class KeyGateway(LLM):
    """The pool, with an HTTP face. One instance per process, one process
    per key set."""

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self._models: dict[str, set] = {}        # entry -> models it can call
        self._probe_failed: set = set()          # entries whose probe failed
        self._model_miss: dict[tuple, float] = {}  # (entry, model) -> when
        self._acct_of: dict[str, str] = {}       # entry -> account label
        self._accts: dict[str, _Account] = {}
        self._grouping_known = False             # measured, not assumed
        self._measured = False                   # grouping came from a burst
        self._grouping_note = "not measured yet"
        self._key_429: dict[str, int] = {}       # entry -> 429s since it served
        self._key_ok_at: dict[str, int] = {}     # entry -> account.served at its last 429
        self._pool_reqs: list = []               # every request, for the cap
        self._last_wait: dict[str, float] = {}   # entry -> the wait it named
        self.stats = {"requests": 0, "served": 0, "rotations": 0,
                      "rate_limited": 0, "unknown_model": 0,
                      "by_key": {}, "since": time.time()}
        self._build_accounts()

    # ---- accounts ----

    def _declared_rpm(self) -> int:
        return int(getattr(self.cfg, "gateway_account_rpm", 0)
                   or DEFAULT_ACCOUNT_RPM)

    def _declared_rpd(self) -> int:
        return int(getattr(self.cfg, "gateway_account_rpd", 0)
                   or DEFAULT_ACCOUNT_RPD)

    def _build_accounts(self) -> None:
        """One _Account per declared account. The config's `account:` names
        the ceiling a key shares; a key with none is its own account."""
        self._accts = {}
        for p in self.cfg.providers:
            # a measured grouping wins; otherwise the config's `account:`
            # decides, and a key with none is its own account
            label = (self._acct_of.get(p.name) if self._measured
                     else None) or p.account or p.name
            self._acct_of[p.name] = label
            if label not in self._accts:
                rpm, rpd = self._declared_rpm(), self._declared_rpd()
                if p.rpm:
                    rpm = min(rpm, p.rpm)
                if p.rpd:
                    rpd = min(rpd, p.rpd)
                self._accts[label] = _Account(label, rpm, rpd)
        self._sync_unknown_cap()

    def _sync_unknown_cap(self) -> None:
        """An unmeasured grouping cannot be trusted to add up: cap the WHOLE
        pool at one account's ceiling until the grouping is measured, so it
        can never overrun a shared account."""
        self._pool_cap = 0 if self._grouping_known else self._declared_rpm()

    def account_of(self, p) -> str:
        return self._acct_of.get(p.name) or p.account or p.name

    def _acct(self, p) -> _Account:
        a = self.account_of(p)
        acc = self._accts.get(a)
        if acc is None:
            acc = _Account(a, self._declared_rpm(), self._declared_rpd())
            self._accts[a] = acc
        return acc

    def _prune(self, acc: _Account, now: float) -> None:
        acc.reqs = [t for t in acc.reqs if now - t < 60]
        acc.day = [t for t in acc.day if now - t < 86400]

    def acct_wait(self, acc: _Account, now: float | None = None) -> float:
        """Seconds until this account has room for one more request: its
        cooldown, its learned rate, or its daily budget, whichever is last."""
        now = now or time.time()
        self._prune(acc, now)
        wait = max(acc.down_until - now, 0.0)
        if acc.rpd and len(acc.day) >= acc.rpd:
            wait = max(wait, max(60.0, 86400 - (now - acc.day[0])))
        rate = acc.rate or 0.0
        if rate and len(acc.reqs) >= rate:
            wait = max(wait, max(0.05, 60 - (now - acc.reqs[0])))
        return wait

    def pool_wait(self, now: float | None = None) -> float:
        """The whole-pool cap that applies while the grouping is unknown."""
        if not self._pool_cap:
            return 0.0
        now = now or time.time()
        self._pool_reqs = [t for t in self._pool_reqs if now - t < 60]
        if len(self._pool_reqs) >= self._pool_cap:
            return max(0.05, 60 - (now - self._pool_reqs[0]))
        return 0.0

    def _note_request(self, p) -> None:
        now = time.time()
        acc = self._acct(p)
        acc.reqs.append(now)
        acc.day.append(now)
        self._pool_reqs.append(now)
        self._take_token(p)

    def _take_token(self, p) -> None:
        """Spend one token of the entry's own bucket WITHOUT waiting.

        The account decides the ceiling; the entry bucket only decides who
        has room next, which is what spreads a pool instead of pinning every
        request on the first key."""
        r = self._rate_of(p) or 1.0
        tokens, ts = self._bucket.get(p.name, (r, time.time()))
        tokens = min(r, tokens + (time.time() - ts) * (r / 60.0))
        self._bucket[p.name] = (max(tokens - 1.0, 0.0), time.time())

    def _note_ok(self, p) -> None:
        acc = self._acct(p)
        acc.served += 1
        acc.ok_streak += 1
        self._key_429[p.name] = 0
        if acc.ok_streak >= PACE_UP_STREAK and acc.rate < acc.ceiling:
            acc.ok_streak = 0
            acc.rate = min(acc.ceiling, max(acc.rate * PACE_UP, acc.rate + 1))

    def note_429(self, p, retry_after: float) -> float:
        """A 429 is a statement about the ACCOUNT, so the account cools and
        its learned pace is cut. The key is not benched: benching each key in
        turn is the cascade that made four keys on one account worse than
        one. A key that keeps 429ing after its account recovered is the one
        thing that earns a key-level cooldown."""
        now = time.time()
        acc = self._acct(p)
        acc.limited += 1
        # the number the server named IS the wait; only a 429 with no
        # Retry-After at all falls back to a minute
        wait = retry_after if retry_after > 0 else 60.0
        acc.down_until = max(acc.down_until, now + wait)
        if now - acc.last_cut >= PACE_CUT_GAP_S:
            acc.last_cut = now
            acc.rate = max(PACE_FLOOR_RPM, min(acc.rate, acc.ceiling) * PACE_DOWN)
            acc.ok_streak = 0
        self._key_429[p.name] = self._key_429.get(p.name, 0) + 1
        served_at_last = self._key_ok_at.get(p.name, 0)
        self._key_ok_at[p.name] = acc.served
        if self._key_429[p.name] >= 2 and acc.served > served_at_last:
            # THE ACCOUNT IS FINE: another key on it served between these two
            # 429s, so this one is the problem and earns a short bench. A
            # 429 with nobody serving in between is the account's, and
            # benching the key for it is the cascade this gateway exists to
            # stop.
            self._down_until[p.name] = now + min(wait, 120.0)
            self._down_reason[p.name] = f"429 twice for {round(min(wait, 120))}s"
        return wait

    # ---- models: per key, learned from a probe, refreshed on 404/403 ----

    def model_ok(self, p, model: str) -> bool:
        if not model:
            return True
        if p.name in self._probe_failed or p.name not in self._models:
            return True                  # never probed: the call is the probe
        return model in self._models[p.name]

    def known_models(self) -> list:
        out = set()
        for ids in self._models.values():
            out |= set(ids)
        return sorted(out)

    def note_model_missing(self, p, model: str) -> None:
        if not model:
            return
        self._models.setdefault(p.name, set()).discard(model)
        self._model_miss[(p.name, model)] = time.time()
        self._down_reason[p.name] = f"cannot call {model}"

    async def _list_models(self, p):
        """The model ids one key can call, or None when the answer is
        unknown (a failed probe must never look like "no models")."""
        url = p.base_url.rstrip("/") + "/models"
        headers = ({} if p.keyless
                   else {"Authorization": f"Bearer {p.api_key()}"})
        try:
            r = await self._client.get(url, headers=headers,
                                       timeout=min(20, p.timeout))
        except (httpx.HTTPError, asyncio.TimeoutError):
            return None, 0
        if r.status_code != 200:
            return None, r.status_code
        try:
            data = r.json()
        except ValueError:
            return None, 0
        ids = {str(m.get("id")) for m in (data.get("data") or [])
               if isinstance(m, dict) and m.get("id")}
        return (ids or None), 200

    async def probe_models(self) -> dict:
        """One GET {base_url}/models per key: the models that key can call.
        A key that cannot call a model is not capacity for it, and this runs
        before any real turn so eligibility is known rather than discovered
        by failing one."""
        out = {}
        for p in self.cfg.providers:
            if not p.api_key() and not p.keyless:
                continue
            ids, status = await self._list_models(p)
            if ids:
                self._models[p.name] = ids
                self._probe_failed.discard(p.name)
                out[p.name] = sorted(ids)
            elif status in (401, 403):
                self._bench_bad_key(p)
                out[p.name] = None
            else:
                self._probe_failed.add(p.name)
                out[p.name] = None
        return out

    def _bench_bad_key(self, p) -> None:
        """A key the vendor rejects outright is dead, and only then is it
        benched for hours."""
        self._fail(p, "billing")
        self._down_reason[p.name] = "bad API key, disabled"

    async def note_auth(self, p, model: str) -> str:
        """A 401/403 is not proof the key is dead: it can be a model this key
        may not call. Ask the vendor with a model list before benching
        anything. Returns 'dead' or 'model'."""
        ids, status = await self._list_models(p)
        if ids:
            self._models[p.name] = ids
            if model and model not in ids:
                self.note_model_missing(p, model)
            return "model"
        if status in (401, 403):
            self._bench_bad_key(p)
            return "dead"
        self._down_reason[p.name] = f"auth error {status or 'unknown'}"
        return "unknown"

    # ---- account discovery: which keys share one budget ----

    def _cache_path(self) -> str:
        return os.path.join(str(getattr(self.cfg, "data_dir", "./data")),
                            "gateway_accounts.json")

    def _cache_key(self) -> dict:
        return {"base_url": sorted({p.base_url for p in self.cfg.providers}),
                "keys": sorted(p.api_key_env for p in self.cfg.providers)}

    def load_grouping(self) -> bool:
        """Reuse a measured grouping for the same key set. Names only."""
        try:
            with open(self._cache_path(), encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            return False
        if saved.get("fingerprint") != self._cache_key():
            return False
        groups = saved.get("groups") or []
        ceiling = saved.get("ceiling")
        env_to_name = {p.api_key_env: p.name for p in self.cfg.providers}
        if not groups or not ceiling:
            return False
        self._acct_of = {}
        self._accts = {}
        for i, envs in enumerate(groups, 1):
            label = f"measured-{i}"
            for env in envs:
                name = env_to_name.get(env)
                if name:
                    self._acct_of[name] = label
        if len(self._acct_of) != len(self.cfg.providers):
            self._acct_of = {}
            self._accts = {}
            return False
        for p in self.cfg.providers:
            acc = _Account(self._acct_of[p.name], int(ceiling),
                           self._declared_rpd())
            acc.measured = True
            self._accts[self._acct_of[p.name]] = acc
        self._grouping_known = True
        self._measured = True
        self._grouping_note = f"measured {int(ceiling)} rpm/account (cached)"
        self._sync_unknown_cap()
        return True

    def save_grouping(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._cache_path()), exist_ok=True)
            groups: dict[str, list] = {}
            env_of = {p.name: p.api_key_env for p in self.cfg.providers}
            for p in self.cfg.providers:
                groups.setdefault(self.account_of(p), []).append(
                    env_of.get(p.name, p.name))
            ceiling = min((a.ceiling for a in self._accts.values()), default=0)
            with open(self._cache_path(), "w", encoding="utf-8") as f:
                json.dump({"fingerprint": self._cache_key(),
                           "groups": list(groups.values()),
                           "ceiling": ceiling,
                           "measured_at": time.time()}, f)
        except OSError:
            pass

    async def _tiny(self, p):
        body = {"model": p.model, "max_tokens": 1,
                "messages": [{"role": "user", "content": "1"}]}
        try:
            return await self._client.post(
                p.base_url.rstrip("/") + "/chat/completions", json=body,
                headers=(self._headers(p)), timeout=min(30, p.timeout))
        except (httpx.HTTPError, asyncio.TimeoutError):
            return None

    async def _exhaust(self, p, cap: int, concurrency: int = 1) -> tuple:
        """Send tiny requests at ONE key until it 429s or `cap` were served.

        Sequential by default: a burst of parallel calls can hit a
        concurrency limiter rather than the account's rate (measured live
        12-16: four in flight tripped a 429 after 16 requests on a key that
        served 28 sequentially), and a concurrency 429 would be read as the
        account's ceiling. The whole measurement is one ceiling of tiny
        calls, once, then cached. Returns (served, retry_after, hit,
        saw_error).
        """
        served, ra, saw_error = 0, 0.0, False
        while served < cap:
            batch = min(concurrency, cap - served)
            rs = await asyncio.gather(*[self._tiny(p) for _ in range(batch)])
            for r in rs:
                if r is None:
                    saw_error = True
                elif r.status_code == 429:
                    ra = max(ra, _retry_after_secs(r))
                    return served, ra, True, saw_error
                elif r.status_code < 400:
                    served += 1
                else:
                    saw_error = True
        return served, ra, False, saw_error

    async def discover_accounts(self, persist: bool = True,
                                concurrency: int = 1) -> dict:
        """Measure which keys share one budget, decisively.

        The vendor exposes no account id and no rate headers, and every key
        gets the same model catalogue, so the only honest signal is
        behaviour - and the signal has to be SEQUENCED, not clustered. Keys
        that 429 in the same second look identical whether they share one
        account or are two accounts that both saturated, and believing the
        wrong one means overrunning a shared account again.

        So: exhaust one key until the vendor throttles it (that account is
        now cooling), then ask every other key ONCE. A key that 429s while
        it is cooling is on the same account; a key that answers is not. The
        next lead is taken from the keys that answered, whose accounts are
        healthy, so no cooldown is ever waited out and the whole measurement
        is a couple of seconds of tiny calls.

        It answers honestly: a key that never 429s, or a probe that errors,
        makes the grouping UNCERTAIN, and an uncertain grouping keeps the
        pool's conservative one-account cap rather than guessing.
        """
        keys = [p for p in self.cfg.providers if p.api_key() or p.keyless]
        if len(keys) < 2:
            self._measured = True
            self._grouping_known = True
            self._grouping_note = "single key: one account"
            self._sync_unknown_cap()
            return {"groups": [[p.api_key_env for p in keys]],
                    "ceiling": None, "known": True,
                    "note": self._grouping_note, "uncertain": []}
        cap = self._declared_rpm() + 6
        groups: list = []
        uncertain: list = []
        ceiling = None
        requests = 0
        remaining = list(keys)
        while remaining:
            lead = remaining[0]
            served, _ra, hit, err = await self._exhaust(lead, cap, concurrency)
            requests += served
            if not hit:
                groups.append([lead.api_key_env])
                uncertain.append(lead.api_key_env)
                remaining = remaining[1:]
                continue
            # the largest uncontaminated measurement: the probes spend
            # part of the later accounts' budget before those accounts
            # are exhausted, so a later group serves fewer before 429
            ceiling = served if ceiling is None else max(ceiling, served)
            mates, healthy = [lead], []
            for other in remaining[1:]:
                r = await self._tiny(other)
                requests += 1
                if r is None:
                    groups.append([other.api_key_env])
                    uncertain.append(other.api_key_env)
                elif r.status_code == 429:
                    mates.append(other)      # cooling with the lead: one account
                elif r.status_code < 400:
                    healthy.append(other)    # a different, healthy account
                else:
                    groups.append([other.api_key_env])
                    uncertain.append(other.api_key_env)
            groups.append([p.api_key_env for p in mates])
            remaining = healthy
        env_to_name = {p.api_key_env: p.name for p in self.cfg.providers}
        self._acct_of = {}
        self._accts = {}
        for i, envs in enumerate(groups, 1):
            label = f"measured-{i}"
            for env in envs:
                name = env_to_name.get(env)
                if name:
                    self._acct_of[name] = label
            acc = _Account(label, int(min(ceiling or self._declared_rpm(),
                                          self._declared_rpm())),
                           self._declared_rpd())
            acc.measured = bool(ceiling)
            self._accts[label] = acc
        self._measured = True
        self._grouping_known = not uncertain and bool(ceiling)
        if self._grouping_known:
            self._grouping_note = (
                f"measured {int(ceiling)} rpm/account across "
                f"{len(groups)} account(s)")
        else:
            self._grouping_note = (
                "uncertain: " + ", ".join(uncertain) + " could not be "
                "measured; pool capped at "
                f"{self._declared_rpm()} rpm total")
        self._sync_unknown_cap()
        if persist and self._grouping_known:
            self.save_grouping()
        return {"groups": groups, "ceiling": ceiling,
                "known": self._grouping_known, "note": self._grouping_note,
                "uncertain": uncertain, "requests_spent": requests}

    # ---- selection ----

    def candidates(self, model: str, now: float | None = None) -> list:
        """Keys that can serve this model right now, best first: the chain's
        own view (enabled, has a key, not cooling), the model filter, and the
        ACCOUNT's budget, then ordered by the headroom each key's own bucket
        has left."""
        now = now or time.time()
        if self.pool_wait(now) > 0:
            return []
        out = []
        for p in self._available():
            if not self.model_ok(p, model):
                continue
            if self.acct_wait(self._acct(p), now) > 0:
                continue
            out.append(p)
        if len(out) > 1:
            out.sort(key=lambda q: self._headroom(q, False), reverse=True)
        return out

    def _busy(self, model: str, now: float, why: str = "") -> Exception:
        """The honest answer when nothing can serve: how long it really is."""
        waits, reasons = [], []
        seen_acct = set()
        for p in self.cfg.providers:
            if not p.api_key() and not p.keyless:
                continue
            if not self.model_ok(p, model):
                continue
            acc = self._acct(p)
            if acc.name not in seen_acct:
                seen_acct.add(acc.name)
                w = self.acct_wait(acc, now)
                if w > 0:
                    waits.append(w)
                    reasons.append(
                        f"{acc.name} {'cooling' if acc.down_until > now else 'at its rate'}")
        pw = self.pool_wait(now)
        if pw > 0:
            waits.append(pw)
            reasons.append("pool cap (grouping unmeasured)")
        if not waits:
            known = self.known_models()
            if model and known and model not in known:
                return UnknownModel(model, known)
            down = [p for p in self.cfg.providers
                    if self._down_until.get(p.name, 0) > now]
            if down:
                return Busy(min(self._down_until[q.name] - now for q in down),
                            model, "keys benched")
            return Busy(30.0, model, why or "no usable key")
        return Busy(min(waits), model, ", ".join(reasons[:4]))

    # ---- transports ----

    def _headers(self, p) -> dict:
        return {} if p.keyless else {"Authorization": f"Bearer {p.api_key()}"}

    def _url(self, p) -> str:
        return p.base_url.rstrip("/") + "/chat/completions"

    def _bump(self, p, field: str) -> None:
        self.stats[field] = self.stats.get(field, 0) + 1
        by = self.stats["by_key"].setdefault(p.name, {"requests": 0, "429": 0})
        by["requests"] += 1
        if field == "rate_limited":
            by["429"] += 1

    async def _pick(self, model: str):
        """One candidate, waiting out a blink rather than refusing it."""
        while True:
            now = time.time()
            cand = self.candidates(model, now)
            if cand:
                return cand[0]
            busy = self._busy(model, now)
            if isinstance(busy, Busy) and 0 < busy.wait <= SERVE_SHORT_WAIT:
                await asyncio.sleep(busy.wait)
                continue
            raise busy

    def _served(self, p) -> None:
        self.stats["served"] += 1
        self._bump(p, "ok")
        self._fails.pop(p.name, None)
        self._note_ok(p)
        self.last_served = p.name
        self.last_account = self.account_of(p)

    def _exhausted(self, tried: list) -> bool:
        usable = max(1, len([p for p in self.cfg.providers
                             if p.api_key() or p.keyless]))
        return len(tried) >= usable * 2 + 1

    async def forward(self, body: dict) -> tuple:
        """Serve one non-streaming completion: (status, headers, bytes)."""
        model = str(body.get("model") or "")
        payload = dict(body)
        self.stats["requests"] += 1
        if not model:
            model = self.cfg.providers[0].model if self.cfg.providers else ""
            payload["model"] = model
        tried: list = []
        in_place = 0
        while True:
            p = await self._pick(model)
            tried.append(p.name)
            self._note_request(p)
            try:
                r = await self._client.post(
                    self._url(p), json=payload, headers=self._headers(p),
                    timeout=p.timeout)
            except (httpx.HTTPError, asyncio.TimeoutError) as e:
                self._fail(p, "5xx")
                self._down_reason[p.name] = type(e).__name__
                if self._exhausted(tried):
                    raise self._busy(model, time.time()) from e
                continue
            status, content = r.status_code, r.content
            if status == 200:
                self._served(p)
                return 200, {"content-type": "application/json"}, content
            if status == 429:
                ra = max(_retry_after_secs(r), _daily_cap_wait(r.text))
                self._bump(p, "rate_limited")
                wait = self.note_429(p, ra)
                if not self.candidates(model, time.time()):
                    if in_place < 1 and 0 < ra <= IN_PLACE_CAP:
                        in_place += 1
                        await asyncio.sleep(ra + 0.2)
                        continue
                    raise Busy(ra or wait, model, f"{p.name} rate limited")
                self.stats["rotations"] += 1
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                continue
            if status == 404 or (status == 403 and _looks_model_miss(r.text)):
                self.note_model_missing(p, model)
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                continue
            if status in (401, 403):
                verdict = await self.note_auth(p, model)
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                if verdict == "unknown":
                    return status, {"content-type": "application/json"}, content
                continue
            if status >= 500:
                self._fail(p, "5xx")
                self._down_reason[p.name] = f"error {status}"
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                continue
            return status, {"content-type": r.headers.get(
                "content-type", "application/json")}, content

    async def stream(self, body: dict):
        """Serve one streaming completion: (status, headers, chunks)."""
        model = str(body.get("model") or "")
        payload = dict(body)
        self.stats["requests"] += 1
        if not model:
            model = self.cfg.providers[0].model if self.cfg.providers else ""
            payload["model"] = model
        tried: list = []
        in_place = 0
        while True:
            p = await self._pick(model)
            tried.append(p.name)
            self._note_request(p)
            cm = self._client.stream("POST", self._url(p), json=payload,
                                     headers=self._headers(p),
                                     timeout=p.timeout)
            try:
                r = await cm.__aenter__()
            except (httpx.HTTPError, asyncio.TimeoutError) as e:
                self._fail(p, "5xx")
                self._down_reason[p.name] = type(e).__name__
                if self._exhausted(tried):
                    raise self._busy(model, time.time()) from e
                continue
            if r.status_code == 200:
                self._served(p)
                return 200, {"content-type": r.headers.get(
                    "content-type", "text/event-stream")}, _stream_body(cm, r)
            try:
                text = (await r.aread()).decode("utf-8", "replace")
            finally:
                await cm.__aexit__(None, None, None)
            status = r.status_code
            if status == 429:
                ra = max(_retry_after_secs(r), _daily_cap_wait(text))
                self._bump(p, "rate_limited")
                wait = self.note_429(p, ra)
                if not self.candidates(model, time.time()):
                    if in_place < 1 and 0 < ra <= IN_PLACE_CAP:
                        in_place += 1
                        await asyncio.sleep(ra + 0.2)
                        continue
                    raise Busy(ra or wait, model, f"{p.name} rate limited")
                self.stats["rotations"] += 1
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                continue
            if status == 404 or (status == 403 and _looks_model_miss(text)):
                self.note_model_missing(p, model)
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                continue
            if status in (401, 403):
                verdict = await self.note_auth(p, model)
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                if verdict == "unknown":
                    return status, {"content-type": "application/json"}, \
                        _bytes_body(text)
                continue
            if status >= 500:
                self._fail(p, "5xx")
                self._down_reason[p.name] = f"error {status}"
                if self._exhausted(tried):
                    raise self._busy(model, time.time())
                continue
            return status, {"content-type": r.headers.get(
                "content-type", "application/json")}, _bytes_body(text)

    def snapshot(self) -> dict:
        """Status with no key material in it: names, states, counts."""
        now = time.time()
        keys = []
        for p in self.cfg.providers:
            down = self._down_until.get(p.name, 0) - now
            keys.append({
                "key": p.name,
                "account": self.account_of(p),
                "model": p.model,
                "has_key": bool(p.api_key() or p.keyless),
                "models_known": (len(self._models[p.name])
                                 if p.name in self._models else None),
                "state": ("cooling" if down > 0 else
                          "no_key" if not (p.api_key() or p.keyless)
                          else "ready"),
                "cooldown_s": round(max(down, 0), 1),
                "reason": self._down_reason.get(p.name, ""),
                "requests": self.stats["by_key"].get(
                    p.name, {}).get("requests", 0),
                "rate_limited": self.stats["by_key"].get(
                    p.name, {}).get("429", 0)})
        accounts = {}
        for name, acc in self._accts.items():
            self._prune(acc, now)
            accounts[name] = {
                "keys": [p.name for p in self.cfg.providers
                         if self.account_of(p) == name],
                "ceiling_rpm": acc.ceiling, "learned_rpm": round(acc.rate, 1),
                "rpm_used": len(acc.reqs), "rpd_limit": acc.rpd,
                "rpd_used": len(acc.day),
                "served": acc.served, "rate_limited": acc.limited,
                "cooldown_s": round(max(acc.down_until - now, 0), 1),
                "wait_s": round(self.acct_wait(acc, now), 1),
                "measured": acc.measured}
        return {"keys": keys, "accounts": accounts,
                "grouping": {"known": self._grouping_known,
                             "note": self._grouping_note,
                             "pool_cap_rpm": self._pool_cap or None},
                "stats": {k: v for k, v in self.stats.items()
                          if k != "by_key"}}


def _looks_model_miss(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in _MISS_WORDS)


async def _stream_body(cm, r):
    """Yield the upstream's raw bytes, then close the stream."""
    try:
        if getattr(r, "is_stream_consumed", False):
            yield r.content
            return
        async for chunk in r.aiter_raw():
            yield chunk
    finally:
        await cm.__aexit__(None, None, None)


async def _bytes_body(text: str):
    yield text.encode()


class Gateway:
    """The HTTP face: asyncio.start_server, like stick/appapi.py, so the
    phone build needs no web framework. Routes are the OpenAI ones an
    instance already speaks."""

    def __init__(self, pool: KeyGateway, host: str = "127.0.0.1",
                 port: int = 8788, token: str = ""):
        self.pool = pool
        self.host = host
        self.port = int(port)
        self.token = token or ""
        self._server = None
        self._stopping = False
        self._boot_tasks: list = []

    async def start(self) -> None:
        if getattr(self.pool.cfg, "gateway_probe", True):
            self._boot_tasks.append(asyncio.create_task(self._boot()))
        self._server = await asyncio.start_server(
            self._client, self.host, self.port)
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]

    async def _boot(self) -> None:
        """Eligibility first, then the account grouping: both are facts the
        pool needs before a real turn, and both are cheaper than learning
        them from failed turns."""
        try:
            await self.pool.probe_models()
        except Exception:
            pass
        try:
            if getattr(self.pool.cfg, "gateway_discover", True) \
                    and not self.pool.load_grouping():
                await self.pool.discover_accounts()
        except Exception:
            pass

    async def serve(self) -> None:
        if self._server is None:
            await self.start()
        try:
            while not self._stopping:
                await asyncio.sleep(0.5)
        finally:
            await self.stop()

    async def serve_guarded(self, app=None) -> None:
        """Serve the gateway, never at the cost of the agent.

        The gateway is an extension (12-16, the owner's rule): Solus runs
        fully without it, so a gateway that is enabled but cannot start (port
        taken, no loopback) must not take the turn path down with it. It
        records why once and returns; the agent keeps using the providers
        directly.
        """
        try:
            await self.start()
        except Exception as e:
            self._server = None
            self._stopping = True
            note = (f"key gateway is off: {type(e).__name__}: {e} - turns "
                    f"use the providers directly")
            if app is not None and not getattr(app, "gateway_absent", ""):
                app.gateway_absent = note
                say = getattr(app, "_say", None)
                if say:
                    try:
                        await say(note)
                    except Exception:
                        pass
            return
        try:
            while not self._stopping:
                await asyncio.sleep(0.5)
        finally:
            await self.stop()

    async def stop(self) -> None:
        self._stopping = True
        for t in self._boot_tasks:
            t.cancel()
        self._boot_tasks = []
        if self._server is not None:
            self._server.close()
            self._server = None

    # ---- http ----

    async def _client(self, reader, writer) -> None:
        try:
            try:
                method, target, headers, body = await asyncio.wait_for(
                    self._read_request(reader), 30)
            except asyncio.TimeoutError:
                await self._json(writer, 408, _err("request timeout"))
                return
            except _Bad as e:
                await self._json(writer, e.status, _err(e.msg))
                return
            if "origin" in headers:
                # a browser page is never a client of this surface
                await self._json(writer, 403, _err("browser origin refused"))
                return
            if self.token:
                got = headers.get("authorization", "")
                got = got[7:].strip() if got[:7].lower() == "bearer " else ""
                if not hmac.compare_digest(got.encode(), self.token.encode()):
                    await self._json(writer, 401, _err("bad token"))
                    return
            await self._route(method, target.split("?")[0], body, writer)
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            pass
        except Exception as e:        # never a stack trace to a client
            try:
                await self._json(writer, 500,
                                 _err(f"gateway error: {type(e).__name__}"))
            except Exception:
                pass
        finally:
            try:
                await writer.drain()
            except Exception:
                pass
            writer.close()

    async def _route(self, method: str, path: str, body: bytes,
                     writer) -> None:
        if method == "GET" and path in ("/healthz", "/health"):
            await self._json(writer, 200, {"ok": True,
                                           "keys": len(self.pool.cfg.providers)})
            return
        if method == "GET" and path in ("/stats", "/v1/stats"):
            await self._json(writer, 200, self.pool.snapshot())
            return
        if method == "GET" and path == "/v1/models":
            await self._json(writer, 200, {
                "object": "list",
                "data": [{"id": m, "object": "model",
                          "created": int(time.time()),
                          "owned_by": "solus-gateway"}
                         for m in self.pool.known_models()]})
            return
        if method == "POST" and path in ("/v1/chat/completions",
                                         "/chat/completions"):
            try:
                req = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await self._json(writer, 400, _err("body is not JSON"))
                return
            if not isinstance(req, dict) or not req.get("messages"):
                await self._json(writer, 400, _err("messages are required"))
                return
            await self._complete(req, writer)
            return
        await self._json(writer, 404, _err("no such route"))

    async def _complete(self, req: dict, writer) -> None:
        want_stream = bool(req.get("stream"))
        try:
            if want_stream:
                status, headers, chunks = await self.pool.stream(req)
            else:
                status, headers, payload = await self.pool.forward(req)
        except UnknownModel as e:
            self.pool.stats["unknown_model"] += 1
            await self._json(writer, 404, {
                "error": {"message": str(e), "type": "invalid_request_error",
                          "code": "unknown_model",
                          "known_models": e.known}})
            return
        except Busy as e:
            # THE HONEST ANSWER: the wait the gateway actually expects, as a
            # Retry-After the app can read, and the same number in words
            await self._json(writer, 429, {
                "error": {"message": str(e), "type": "rate_limit_error",
                          "code": "all_keys_busy",
                          "retry_after": round(e.wait, 1),
                          "reason": e.reason}},
                extra={"retry-after": str(int(max(1, round(e.wait))))})
            return
        if status != 200:
            body = payload if not want_stream else await _drain(chunks)
            await self._send(writer, status, headers.get(
                "content-type", "application/json"), body)
            return
        if not want_stream:
            await self._send(writer, 200, headers.get(
                "content-type", "application/json"), payload)
            return
        writer.write(b"HTTP/1.1 200 OK\r\n")
        writer.write(b"Content-Type: text/event-stream\r\n")
        writer.write(b"Cache-Control: no-cache\r\n")
        writer.write(b"Transfer-Encoding: chunked\r\n\r\n")
        await writer.drain()
        try:
            async for chunk in chunks:
                if not chunk:
                    continue
                writer.write(f"{len(chunk):X}\r\n".encode())
                writer.write(chunk)
                writer.write(b"\r\n")
                await writer.drain()
        finally:
            writer.write(b"0\r\n\r\n")
            await writer.drain()

    async def _read_request(self, reader) -> tuple:
        head = await reader.readuntil(b"\r\n\r\n")
        if len(head) > 65536:
            raise _Bad(431, "headers too big")
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split()
        if len(parts) < 2:
            raise _Bad(400, "bad request line")
        method, target = parts[0].upper(), parts[1]
        headers = {}
        for line in lines[1:]:
            if not line or ":" not in line:
                continue
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        n = 0
        if headers.get("content-length"):
            try:
                n = int(headers["content-length"])
            except ValueError:
                raise _Bad(400, "bad content-length")
        if n > MAX_BODY:
            raise _Bad(413, "body too big")
        body = b""
        if n:
            body = await reader.readexactly(n)
        return method, target, headers, body

    async def _json(self, writer, status: int, obj, extra=None) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        await self._send(writer, status, "application/json", data, extra)

    async def _send(self, writer, status: int, ctype: str, data: bytes,
                    extra=None) -> None:
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized",
                  403: "Forbidden", 404: "Not Found", 408: "Request Timeout",
                  413: "Payload Too Large", 429: "Too Many Requests",
                  431: "Request Header Fields Too Large",
                  500: "Internal Server Error"}.get(status, "OK")
        head = [f"HTTP/1.1 {status} {reason}",
                f"Content-Type: {ctype}",
                f"Content-Length: {len(data)}",
                "Connection: close"]
        for k, v in (extra or {}).items():
            head.append(f"{k}: {v}")
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode())
        writer.write(data)
        await writer.drain()


async def _drain(chunks) -> bytes:
    out = b""
    async for c in chunks:
        out += c
    return out


class _Bad(Exception):
    def __init__(self, status: int, msg: str):
        self.status = status
        self.msg = msg
        super().__init__(msg)


def _err(msg: str) -> dict:
    return {"error": {"message": msg, "type": "invalid_request_error"}}


def register(app):
    """One-line hook for agent.py: builds the gateway when the config asks
    for it and keeps it as app.gateway. The agent then runs
    `app.gateway.serve()` in its loop list."""
    cfg = app.cfg
    if not getattr(cfg, "gateway_enabled", False):
        return None
    if getattr(app, "_worker_child", False):
        return None
    pool = KeyGateway(cfg)
    srv = Gateway(pool, host=getattr(cfg, "gateway_host", "127.0.0.1"),
                  port=getattr(cfg, "gateway_port", 8788),
                  token=os.environ.get(
                      getattr(cfg, "gateway_token_env",
                              "SOLUS_GATEWAY_TOKEN"), ""))
    app.gateway = srv
    return srv


async def main_async(args) -> None:
    cfg = load_config(args.config)
    if args.host:
        cfg.gateway_host = args.host
    if args.port:
        cfg.gateway_port = args.port
    pool = KeyGateway(cfg)
    if args.discover:
        found = await pool.discover_accounts(persist=True)
        print(json.dumps(found, indent=2), flush=True)
        return
    token = os.environ.get(getattr(cfg, "gateway_token_env",
                                   "SOLUS_GATEWAY_TOKEN"), "")
    srv = Gateway(pool, host=cfg.gateway_host or "127.0.0.1",
                  port=int(cfg.gateway_port or 8788), token=token)
    await srv.start()
    print(f"key gateway on http://{srv.host}:{srv.port} "
          f"({len(cfg.providers)} keys, "
          f"{len({pool.account_of(p) for p in cfg.providers})} account(s), "
          f"grouping: {pool._grouping_note})", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await srv.stop()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(
        description="Solus key gateway: one OpenAI-compatible surface in "
                    "front of the model keys.")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--host", default="")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--discover", action="store_true",
                    help="measure which keys share an account, cache it, exit")
    args = ap.parse_args(argv)
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
