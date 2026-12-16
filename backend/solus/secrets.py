"""Model-blind secrets. The model only ever sees a name, written in a tool
argument as {{secret:NAME}}. The code swaps in the value at the last moment,
and only on a host the secret is allowed for. Values never go into prompts,
tool results, traces or logs: results are scrubbed of them.

At rest (12-16): data/secrets.json is a Fernet envelope, not a dict of
values, encrypted with data/secrets.key (0600, 32 random bytes, created on
first use). A disk snapshot, a backup or a copied data dir then holds no
readable credential. A legacy plaintext file is encrypted and replaced the
first time it is read, and no plaintext copy is left behind. If the
`cryptography` dependency is missing the store falls back to the 0600
plaintext file it always had, and `encrypted()` says which one is live so
nobody has to guess.

data/secrets.json (mode 0600): {"v": 2, "alg": "fernet", "data": "<token>"}
with the plain dict inside. The plaintext form was {"NAME": {"value": ...,
"hosts": [...]}}.
"""
from __future__ import annotations

import json
import os
import re

from . import netpolicy

_PH = re.compile(r"\{\{\s*secret:([A-Za-z0-9_.-]+)\s*\}\}")
_path = ""
_cache: dict = {}

_ENVELOPE_V = 2
_KEY_FILE = "secrets.key"


def configure(data_dir: str) -> None:
    global _path, _cache
    _path = os.path.join(data_dir, "secrets.json")
    _cache = {}
    # A RESTART MUST NOT REOPEN THE WINDOW (main 12-16): the redactor's literal
    # set is per process, and the chat egress path masks only registered
    # literals. Without this, every stored secret is in clear on that path from
    # boot until something happens to save again.
    for ent in _load().values():
        if isinstance(ent, dict):
            _register(str(ent.get("value") or ""))


def _key_path() -> str:
    return os.path.join(os.path.dirname(_path) or ".", _KEY_FILE)


def available() -> bool:
    """True when the crypto dependency is installed (no side effects)."""
    try:
        import cryptography  # noqa: F401
        return True
    except Exception:          # noqa: BLE001 - a missing dep is a known state
        return False


def encrypted() -> bool:
    """True when values are stored encrypted at rest."""
    return available()


def _key(create: bool = True) -> bytes | None:
    """The Fernet key: 32 bytes, mode 0600, created on first use. None when
    the dependency is missing, which is the plaintext fallback."""
    if not available():
        return None
    p = _key_path()
    try:
        with open(p, "rb") as fh:
            k = fh.read().strip()
        if len(k) >= 32:
            try:
                os.chmod(p, 0o600)      # a loosened key is tightened, not used
            except OSError:
                pass
            return k
    except OSError:
        pass
    if not create:
        return None
    from cryptography.fernet import Fernet
    k = Fernet.generate_key()
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(k)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return k


def _read() -> dict:
    """The stored dict, decrypting it, and migrating a plaintext file on the
    way through. Never raises: an unreadable store reads as empty."""
    if not _path or not os.path.exists(_path):
        return {}
    try:
        with open(_path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    if isinstance(obj, dict) and obj.get("v") == _ENVELOPE_V \
            and isinstance(obj.get("data"), str):
        k = _key()
        if k is None:
            return {}
        try:
            from cryptography.fernet import Fernet
            plain = Fernet(k).decrypt(obj["data"].encode())
            out = json.loads(plain.decode("utf-8"))
        except Exception:          # noqa: BLE001 - wrong key or a bad file
            return {}
        return out if isinstance(out, dict) else {}
    if not isinstance(obj, dict):
        return {}
    # legacy plaintext: encrypt and replace it now, leaving no plain copy.
    # If the rewrite cannot happen (read-only dir, a full disk) the values
    # still work for this process: a store that will not migrate must not
    # take a reply down with it.
    if obj:
        try:
            _write(obj)
        except Exception:      # noqa: BLE001 - see above
            pass
    return obj


def _load() -> dict:
    global _cache
    if not _cache:
        _cache = _read()
    return _cache


def names() -> list[str]:
    return sorted(_load())


class SecretError(Exception):
    pass


def has_placeholder(text) -> bool:
    return isinstance(text, str) and bool(_PH.search(text))


def resolve(text, url: str):
    """Replace placeholders with values for this page. Raises SecretError
    (a message safe to show the model) when unknown or not allowed here."""
    if not isinstance(text, str) or not _PH.search(text):
        return text
    host = netpolicy.host_of(url)
    store = _load()

    def sub(m):
        name = m.group(1)
        ent = store.get(name)
        if not isinstance(ent, dict) or "value" not in ent:
            raise SecretError(f"no secret named {name}")
        hosts = [h.lower().lstrip("*.") for h in ent.get("hosts") or []]
        if not hosts or not any(host == h or host.endswith("." + h)
                                for h in hosts):
            raise SecretError(f"secret {name} is not allowed on this site")
        return str(ent["value"])
    return _PH.sub(sub, text)


def scrub(text: str) -> str:
    """Remove any stored secret value from text."""
    if not isinstance(text, str):
        return text
    for ent in _load().values():
        v = str(ent.get("value", "")) if isinstance(ent, dict) else ""
        if len(v) >= 4 and v in text:
            text = text.replace(v, "[secret]")
    return text


def _write(store: dict) -> None:
    global _cache
    if not _path:
        raise SecretError("no data directory")
    os.makedirs(os.path.dirname(_path) or ".", exist_ok=True)
    body = json.dumps(store)
    k = _key()
    if k is not None:
        from cryptography.fernet import Fernet
        token = Fernet(k).encrypt(body.encode("utf-8")).decode()
        payload = json.dumps({"v": _ENVELOPE_V, "alg": "fernet",
                              "data": token})
    else:
        payload = body                     # the 0600 plaintext fallback
    tmp = _path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(payload)
    os.replace(tmp, _path)
    os.chmod(_path, 0o600)
    _cache = store


def _register(value: str) -> None:
    """Register a value with the redactor's literal filter, or refuse the save.

    The store has two consumers and they are not the same filter: redact()
    masks registered literals AND scrubs the store, while redact_literals() -
    the chat egress path, telegram.py and whatsapp.py - masks registered
    literals only. A value that is stored and not registered is therefore
    masked on the reply and summary paths and in clear on egress. Refusing the
    save when registration cannot happen is the strict half: a store that
    cannot protect what it holds should not accept it.

    The floor lives in redact.register_secret (8), not here; this only calls
    it. Imported inside the function because redact imports this module.
    """
    if not value:
        return
    try:
        from .redact import register_secret
    except Exception as e:            # noqa: BLE001
        raise SecretError("cannot register this value for redaction ("
                          + type(e).__name__ + "), so it was not stored")
    register_secret(value)


def save(name: str, value: str, hosts: list) -> None:
    """Write-only: the value is stored, never returned by any call."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", name or ""):
        raise SecretError("bad name")
    hosts = [str(h).strip().lower().lstrip("*.") for h in hosts or []
             if str(h).strip()]
    if not hosts:
        raise SecretError("list at least one host")
    if not isinstance(value, str) or not value:
        raise SecretError("empty value")
    store = dict(_load())
    store[name] = {"value": value, "hosts": hosts}
    # ONE PLACE, AT THE WRITE (main 12-16): nothing is stored without being
    # registered, so no caller - a tool, an import, a migration - can walk
    # through a window between the write and the registration. Registration
    # before the write: a value registered and not stored only over-masks.
    _register(value)
    _write(store)


def delete(name: str) -> bool:
    store = dict(_load())
    if name not in store:
        return False
    del store[name]
    _write(store)
    return True


def listing() -> list[dict]:
    """Names and hosts only."""
    return [{"name": n, "hosts": list(e.get("hosts") or [])}
            for n, e in sorted(_load().items()) if isinstance(e, dict)]
