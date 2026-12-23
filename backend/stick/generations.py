"""A config change is a new generation, and a turn keeps the one it began on.

The mechanism is Hermes' policy generation, read from
`gateway/session_policy_refresh.py` at f19ebcf4 (NousResearch/hermes-agent,
2026-12-17): config-derived settings are re-derived from the live config and
committed as a *new generation*; a turn already running keeps the generation
it was admitted under; an explicit pick for the turn beats the generation.

What is not taken from them: their policy is per session and hangs off the
profile model, with the derived fields written into a policy row and private
values rotated through a secrets store. Stick has one owner and one config
file, so a generation here is a snapshot of the config-derived fields and the
commit point is the turn boundary - there is no session row to store it on and
no profiles to introduce.

Why it exists: a config change used to reach a running turn the moment the
object was reloaded, so a model or an approval mode could change under work
already in progress. Here a change is noticed at a boundary, held while a turn
is open, and committed only when no turn is running.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field, replace

# the config-derived fields a generation carries. Model routing and the
# approval mode are the two that change what a turn does.
_POLICY_KEYS = ("approval_mode",)


def _provider_tuple(p) -> tuple:
    return (p.name, p.base_url, p.api_key_env, p.model)


def snapshot(cfg) -> dict:
    """The config-derived values a turn depends on."""
    values = {k: getattr(cfg, k, None) for k in _POLICY_KEYS}
    values["providers"] = [_provider_tuple(p) for p in (cfg.providers or [])]
    return values


def digest(values: dict) -> str:
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Generation:
    rev: int
    digest: str
    values: dict = field(default_factory=dict)

    @property
    def approval_mode(self):
        return self.values.get("approval_mode")

    @property
    def providers(self) -> list:
        return list(self.values.get("providers") or [])

    def with_pick(self, model: str | None) -> "Generation":
        """An explicit pick for this turn beats the generation: the picked
        model goes first in the route, the rest of the order is untouched."""
        if not model:
            return self
        provs = self.providers
        picked = [p for p in provs if p[3] == model]
        if not picked:
            return self
        rest = [p for p in provs if p[3] != model]
        return replace(self, values={**self.values, "providers": picked + rest})


class Generations:
    """The live generation, the one waiting for a boundary, and the count of
    turns admitted on the live one.

    `observe` notices a changed file and builds the next generation; `open`
    admits a turn on the live generation; `close` commits the waiting one when
    the last admitted turn has finished. Nothing here reads the file on its
    own: the caller decides when to look, which keeps a turn's I/O out of it.
    """

    def __init__(self):
        self._live: Generation | None = None
        self._pending: Generation | None = None
        self._open = 0
        self._stamp: tuple | None = None

    @property
    def live(self) -> Generation | None:
        return self._live

    @property
    def pending(self) -> Generation | None:
        return self._pending

    @property
    def open_turns(self) -> int:
        return self._open

    def seed(self, cfg) -> Generation:
        """The generation the process booted on."""
        if self._live is None:
            values = snapshot(cfg)
            self._live = Generation(rev=1, digest=digest(values), values=values)
        return self._live

    def observe(self, path: str, load) -> Generation | None:
        """Look at the file; return the new generation when it changed.

        `load` is stick.config.load, passed in so a broken file raises here
        and the caller decides - a config that will not parse must not become
        a generation, and must not stop the turn that noticed it."""
        if not path or not os.path.exists(path):
            return None
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size)
        if self._stamp == stamp:
            return None
        self._stamp = stamp
        cfg = load(path)
        values = snapshot(cfg)
        d = digest(values)
        if self._live is not None and d == self._live.digest:
            return None
        self._pending = Generation(
            rev=(self._live.rev if self._live else 0) + 1, digest=d, values=values)
        return self._pending

    def open(self, pick: str | None = None) -> Generation:
        """Admit a turn. It runs on the live generation, whatever arrives
        while it runs."""
        gen = self._live
        if gen is None:
            raise RuntimeError("no generation seeded")
        self._open += 1
        return gen.with_pick(pick)

    def close(self, apply=None) -> Generation | None:
        """A turn finished. When it was the last one open and a generation is
        waiting, that generation becomes live and is applied to the config."""
        self._open = max(0, self._open - 1)
        if self._open or self._pending is None:
            return None
        gen, self._pending = self._pending, None
        self._live = gen
        if apply is not None:
            apply(gen)
        return gen


def apply_generation(cfg, gen: Generation) -> None:
    """Put a generation's values onto the live config. Only the fields the
    generation carries, and only the provider entries it names."""
    from .config import Provider
    for k in _POLICY_KEYS:
        if k in gen.values:
            setattr(cfg, k, gen.values[k])
    provs = gen.providers
    if provs:
        by_name = {p.name: p for p in (cfg.providers or [])}
        out = []
        for name, base, env, model in provs:
            old = by_name.get(name)
            if old is None:
                out.append(Provider(name=name, base_url=base,
                                    api_key_env=env, model=model))
            else:
                old.base_url, old.api_key_env, old.model = base, env, model
                out.append(old)
        cfg.providers = out
