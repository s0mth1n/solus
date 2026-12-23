"""API keys for model providers, set from the app's API keys screen.

The catalog mirrors the env var names the Hermes desktop settings list.
Keys are write-only: the list says set or unset plus a masked hint, never
the value. A saved key goes into the process environment at once and into
data/provider_env.json (mode 0600), and is scrubbed by exact value from all
tool output and logs."""
from __future__ import annotations

import json
import os
import re

from . import redact

# (env var, label, group)
CATALOG: list[tuple[str, str, str]] = [
    ("OPENROUTER_API_KEY", "OpenRouter", "Aggregators"),
    ("NVIDIA_API_KEY", "NVIDIA NIM", "Aggregators"),
    ("ANTHROPIC_API_KEY", "Anthropic", "Major labs"),
    ("OPENAI_API_KEY", "OpenAI", "Major labs"),
    ("GEMINI_API_KEY", "Google Gemini", "Major labs"),
    ("GOOGLE_API_KEY", "Google AI Studio", "Major labs"),
    ("XAI_API_KEY", "xAI", "Major labs"),
    ("MISTRAL_API_KEY", "Mistral", "Major labs"),
    ("DEEPSEEK_API_KEY", "DeepSeek", "Major labs"),
    ("GROQ_API_KEY", "Groq", "Inference"),
    ("AMD_API_KEY", "AMD Radeon Cloud", "Inference"),
    ("TOGETHER_API_KEY", "Together AI", "Inference"),
    ("FIREWORKS_API_KEY", "Fireworks", "Inference"),
    ("CEREBRAS_API_KEY", "Cerebras", "Inference"),
    ("HF_TOKEN", "Hugging Face", "Inference"),
    ("ZAI_API_KEY", "Z.AI", "Other"),
    ("MOONSHOT_API_KEY", "Moonshot", "Other"),
    ("MINIMAX_API_KEY", "MiniMax", "Other"),
    ("PERPLEXITY_API_KEY", "Perplexity", "Other"),
]
# env var -> (provider slug, OpenAI-compatible base URL). The app's model
# page lists every provider that has a key; Stick calls them as
# "key-<slug>". Perplexity has no model list endpoint.
ENDPOINTS: dict[str, tuple[str, str]] = {
    "OPENROUTER_API_KEY": ("openrouter", "https://openrouter.ai/api/v1"),
    "NVIDIA_API_KEY": ("nvidia", "https://integrate.api.nvidia.com/v1"),
    "ANTHROPIC_API_KEY": ("anthropic", "https://api.anthropic.com/v1"),
    "OPENAI_API_KEY": ("openai", "https://api.openai.com/v1"),
    "GEMINI_API_KEY": ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "GOOGLE_API_KEY": ("google", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "XAI_API_KEY": ("xai", "https://api.x.ai/v1"),
    "MISTRAL_API_KEY": ("mistral", "https://api.mistral.ai/v1"),
    "DEEPSEEK_API_KEY": ("deepseek", "https://api.deepseek.com/v1"),
    "GROQ_API_KEY": ("groq", "https://api.groq.com/openai/v1"),
    # Token Factory: the free OpenAI-compatible endpoint on Radeon GPUs
    # (rc- keys, daily point cap). Its /models is the source of truth for
    # which model ids it serves today.
    "AMD_API_KEY": ("amd", "https://developer.amd.com.cn/radeon/api/v1"),
    "TOGETHER_API_KEY": ("together", "https://api.together.xyz/v1"),
    "FIREWORKS_API_KEY": ("fireworks", "https://api.fireworks.ai/inference/v1"),
    "CEREBRAS_API_KEY": ("cerebras", "https://api.cerebras.ai/v1"),
    "HF_TOKEN": ("huggingface", "https://router.huggingface.co/v1"),
    "ZAI_API_KEY": ("zai", "https://api.z.ai/api/paas/v4"),
    "MOONSHOT_API_KEY": ("moonshot", "https://api.moonshot.ai/v1"),
    "MINIMAX_API_KEY": ("minimax", "https://api.minimax.io/v1"),
    "PERPLEXITY_API_KEY": ("perplexity", "https://api.perplexity.ai"),
}
# env var -> (auth style, extra headers) for a provider that does not take
# a bearer token. An entry made from one of these keys keeps that style, so
# a catalog entry calls its endpoint the way the endpoint expects.
ENDPOINT_AUTH: dict[str, tuple[str, dict]] = {
    "ANTHROPIC_API_KEY": ("x_api_key", {"anthropic-version": "2023-06-01"}),
}
_NAMES = {n for n, _l, _g in CATALOG}
# the store's own bookkeeping key, never a provider
_ROTATED = "_rotated"
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")


def label_for(name: str, env: str) -> str:
    """Display label for a provider entry: the brand for its key, plus
    the entry's own suffix: nim-main with NVIDIA_API_KEY is "NVIDIA NIM ·
    main". An entry made from a key (key-*) or with no suffix is just the
    brand; an unknown key falls back to the entry name."""
    brands = {e: l for e, l, _g in CATALOG}
    brand = brands.get(env) or brands.get(re.sub(r"_\d+$", "", env or ""))
    if not brand:
        return name
    if name.startswith("key-") or "-" not in name:
        return brand
    rest = name.split("-", 1)[1].replace("-", " ").strip()
    return f"{brand} \u00b7 {rest}" if rest else brand


class ProviderEnvError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


def mask(v: str) -> str:
    """At most 8 chars: bullets only. Longer: first4...last4."""
    if not v:
        return ""
    if len(v) <= 8:
        return "\u2022" * len(v)
    return v[:4] + "..." + v[-4:]


class ProviderEnv:
    def __init__(self, data_dir: str, extra_names=()):
        self.path = os.path.join(data_dir, "provider_env.json")
        self.extra = set(extra_names)       # env names the config's providers use

    def _load(self) -> dict:
        try:
            with open(self.path) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _rotated(self) -> set:
        """Names whose current value was set HERE, so the store outranks a
        stale copy in the deploy environment (see load_into_env)."""
        return set(self._load().get(_ROTATED) or ())

    def _save(self, d: dict) -> None:
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, self.path)

    def load_into_env(self) -> None:
        """At start: every key we can see is registered for redaction, and the
        app's saved value wins where it is a rotation.

        A ROTATION BEATS THE ENVIRONMENT (main 12-16). The rule used to be
        "the real environment wins", which is right for a key the deployment
        set and wrong for one rotated here: the deploy file still carries the
        old key, so the next restart silently put the old credential back in
        use and the rotation looked like it had worked. A name is only marked
        rotated when the app itself set it, so the deployment's key still wins
        everywhere else.

        EVERY KEY IS REGISTERED, whichever place it came from (main 12-16).
        Only the saved ones were, so a key that came from the environment was
        never scrubbed and any tool that printed it printed it in the clear."""
        rotated = self._rotated()
        for k, v in self._load().items():
            if k.startswith("_") or not isinstance(v, str) or not v:
                continue
            redact.register_secret(v)
            if k in rotated or not os.environ.get(k):
                os.environ[k] = v
        # EVERY NAME WE CAN SEE, not only the catalog (main 12-16). A config
        # can declare its own provider with its own env name, and those names
        # arrive in self.extra; walking the catalog alone left that key
        # unregistered, which is the same defect one door further along.
        # A name nothing tells us about is not registered: the environment is
        # not enumerated looking for key-shaped values, because a guess that is
        # wrong either scrubs ordinary text or misses a secret while looking
        # thorough.
        for k in set(rotated) | _NAMES | self.extra:
            v = os.environ.get(k)
            if v:
                redact.register_secret(v)

    def listing(self) -> list[dict]:
        saved = self._load()
        rows = []
        known = [(n, l, g) for n, l, g in CATALOG]
        for n in sorted(self.extra - _NAMES):
            known.append((n, n, "From config"))
        for n, label, group in known:
            v = os.environ.get(n) or saved.get(n) or ""
            rows.append({"env": n, "label": label, "group": group,
                         "set": bool(v), "hint": mask(v),
                         "source": ("app" if saved.get(n)
                                    else "environment" if v else "")})
        return rows

    def _check_name(self, name) -> str:
        if not isinstance(name, str) or not _ENV_NAME.match(name):
            raise ProviderEnvError(400, "env must be an upper case name")
        if name not in _NAMES and name not in self.extra:
            raise ProviderEnvError(404, "unknown provider key")
        return name

    def set(self, name, value) -> dict:
        name = self._check_name(name)
        if not isinstance(value, str) or not value.strip():
            raise ProviderEnvError(400, "value is the key text")
        value = value.strip()
        if len(value) < 8 or len(value) > 512 or re.search(r"\s", value):
            raise ProviderEnvError(400, "that does not look like an API key")
        d = self._load()
        old = d.get(name) or os.environ.get(name)
        d[name] = value
        # a rotation is remembered as one, so the next start does not hand the
        # old credential back from the environment
        rot = set(d.get(_ROTATED) or ())
        rot.add(name)
        d[_ROTATED] = sorted(rot)
        self._save(d)
        if old and old != value:
            # the value being replaced is still a credential and may still be
            # echoed by a log line or a stale row; keep it scrubbed
            redact.register_secret(old)
        redact.register_secret(value)
        os.environ[name] = value
        return {"env": name, "set": True, "hint": mask(value)}

    def rotate(self, name, value) -> dict:
        """Set a key and mark it as this app's, so it outranks the deploy
        environment at the next start. Same write path as `set`."""
        return self.set(name, value)

    def delete(self, name) -> dict:
        name = self._check_name(name)
        d = self._load()
        old = d.pop(name, None)
        self._save(d)
        if old:
            redact.forget_secret(old)
            if os.environ.get(name) == old:
                del os.environ[name]
        return {"env": name, "set": bool(os.environ.get(name)),
                "hint": mask(os.environ.get(name, ""))}
