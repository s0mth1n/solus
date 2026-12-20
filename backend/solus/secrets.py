"""Model-blind secrets. The model only ever sees a name, written in a tool
argument as {{secret:NAME}}. The code swaps in the value at the last moment,
and only on a host the secret is allowed for. Values never go into prompts,
tool results, traces or logs: results are scrubbed of them.

At rest (12-16): data/secrets.json is a Fernet envelope, not a dict of
values, encrypted with data/secrets.key (0600, 32 random bytes, created on
first use). What that buys is narrower than it looks, and the key file is why:
secrets.key sits in the same directory as the envelope, so a snapshot, a
backup or a copy of the data dir that takes the whole directory carries the key
with it and the values are readable to whoever holds it. What the envelope does
buy is that a copy holding only secrets.json is useless, and the file is not
readable in place without the key beside it. Keeping the key outside the data
dir is the obvious improvement and it is a migration, not a fix. A legacy
plaintext file is encrypted and replaced the first time it is read, and no
plaintext copy is left behind. If the `cryptography` dependency is missing the
store falls back to the 0600 plaintext file it always had, and `encrypted()`
says which one is live so nobody has to guess.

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


class NotBoundError(SecretError):
    """The item exists and this page is a real http(s) origin, but the item
    is not saved for it and has not been allowed on it (issue 100, piece 1).

    Same sentence as before; the subclass only lets vaultgate tell this case
    (which an owner's tap can answer) from an unknown name or a page with no
    origin (which no tap can)."""

    def __init__(self, msg: str, name: str = "", origin: str = ""):
        super().__init__(msg)
        self.name = name
        self.origin = origin


def has_placeholder(text) -> bool:
    return isinstance(text, str) and bool(_PH.search(text))


def substitute(text, values: dict) -> str:
    """Replace each placeholder in TEXT with values[NAME]. The caller has
    already decided every name may fill here (browser._credential_for)."""
    return _PH.sub(lambda m: str(values[m.group(1)]), text)


def placeholder_names(text) -> list[str]:
    """The item names TEXT refers to, in order, each once."""
    out: list[str] = []
    if isinstance(text, str):
        for m in _PH.finditer(text):
            if m.group(1) not in out:
                out.append(m.group(1))
    return out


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


def origins_of(name: str) -> list[str]:
    """The exact origins this item is bound to: its own list when it has one,
    otherwise https://<host> for each allowed host."""
    ent = _load().get(name)
    if not isinstance(ent, dict):
        return []
    want = [str(o).rstrip("/").lower() for o in (ent.get("origins") or [])]
    if want:
        return want
    return ["https://" + str(h).lower().lstrip("*.")
            for h in (ent.get("hosts") or []) if str(h).strip()]


def resolve_origin(name: str, origin: str) -> str:
    """The value of a stored secret, only when this exact origin is one the
    item is bound to. Exact means scheme, host and port as one string: a
    plain-http page, a different port or a lookalike host never matches, and
    the error names the origin, never the value.

    THE REFUSAL IS A SENTENCE, NOT A SILENCE (12-17). A credential that
    quietly fails to appear is the failure this check exists to avoid, so the
    refusal names the record, the site it was saved for and the page it was
    asked on, and says how to make it work there."""
    store = _load()
    ent = store.get(name)
    if not isinstance(ent, dict) or "value" not in ent:
        raise SecretError(f"no secret named {name}")
    want = origins_of(name)
    have = (origin or "").rstrip("/").lower()
    # AN ORIGIN HE ALWAYS-ALLOWED BY TAP COUNTS (issue 100, piece 1). It is a
    # stored permission kept apart from the saved origins, so he can see it
    # and revoke it (revoke_origin), and vaultgate writes a ledger row for
    # each fill that uses it.
    if have and have in want + granted_origins(name):
        return str(ent["value"])
    saved = ", ".join(want) or "no origin"
    here = have or "not an http(s) page"
    msg = (f"{name} was saved for {saved}, and this page is {here}. "
           f"It only fills on the site it was saved for, so save it again "
           f"for {here} to use it here.")
    if have.startswith(("http://", "https://")):
        raise NotBoundError(msg, name=name, origin=have)
    raise SecretError(msg)


def resolve_for_origin(text, origin: str):
    """Replace placeholders for a fill into a BROWSER page, exact origin only.

    The browser paths now resolve through browser._credential_for ->
    vaultgate.value_for -> resolve_origin, which adds the owner's tap for
    another site (issue 100, piece 1); this stays as the synchronous,
    no-tap form of the same exact-origin rule.

    THE ONE PLACE A BROWSER CREDENTIAL IS RESOLVED (12-17). browser_type on
    the accessibility path, browser_type on the selector path and the
    whole-form browser_fill all called `resolve`, which matches the host and
    accepts any scheme or port; only browser_vault asked for the exact
    origin. A page on another port, or a plain-http page, therefore got a
    value the item was never bound to. Every browser path now comes through
    here, and browser_vault's fill is the behaviour this copies rather than a
    fourth implementation.

    A value with no placeholder is returned unchanged: typing an ordinary
    string is not a credential fill. Non-browser consumers (the OAuth token
    exchange, MCP request headers) keep `resolve`, which is a host policy and
    not an origin one."""
    if not isinstance(text, str) or not _PH.search(text):
        return text
    have = str(origin or "").rstrip("/").lower()
    if not have:
        raise SecretError(
            "this page has no http(s) origin, so a saved credential cannot "
            "be bound to it")

    def sub(m):
        return resolve_origin(m.group(1), have)
    return _PH.sub(sub, text)


def kind_of(name: str) -> str:
    ent = _load().get(name)
    k = str((ent or {}).get("kind") or "") if isinstance(ent, dict) else ""
    return k or "login"


def scrub(text: str) -> str:
    """Remove any stored secret value from text.

    The token is [redacted], the same one redact.py, audit.py and the trace
    sites write (12-20). It used to be [secret], which made the product's
    promise unverifiable from outside: a grep or a check for [redacted] could
    not see anything this path masked, and a reader could not tell the
    product's masking from a literal the model wrote. A mask that names what
    it took out keeps its kind inside the same token - export.py writes
    [redacted credential] - so every mask still starts with [redacted.
    """
    if not isinstance(text, str):
        return text
    for ent in _load().values():
        v = str(ent.get("value", "")) if isinstance(ent, dict) else ""
        if len(v) >= SCRUB_MIN and v in text:
            text = text.replace(v, "[redacted]")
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


def save(name: str, value: str, hosts: list, origins=None) -> None:
    """Write-only: the value is stored, never returned by any call.

    A save over an existing name is a fresh binding: the hosts and origins
    given here are the whole of it, and any origin the owner always-allowed
    by tap for the old entry is dropped (generate, a change of the value,
    keeps them).

    A value shorter than REDACT_MIN is refused rather than stored: the
    exact-match set the chat egress path masks with starts at that length, so
    a shorter one would be accepted here and then printed in clear there.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", name or ""):
        raise SecretError("bad name")
    hosts = [str(h).strip().lower().lstrip("*.") for h in hosts or []
             if str(h).strip()]
    if not hosts:
        raise SecretError("list at least one host")
    if not isinstance(value, str) or not value:
        raise SecretError("empty value")
    # THE FLOOR IS THE REDACTOR'S OWN (main 12-16): REDACT_MIN is the length
    # below which no path masks reliably, and register_secret() ignores
    # anything shorter, so _register below would store a value it did not
    # register. Refusing it at the write keeps what is stored and what is
    # masked the same set. The reason states the minimum and the consequence;
    # the value is never echoed.
    if len(value) < REDACT_MIN:
        raise SecretError(
            f"a secret value must be at least {REDACT_MIN} characters: "
            "below that it is not registered for masking, so it is not "
            "covered where it appears in Telegram or WhatsApp output")
    store = dict(_load())
    ent = {"value": value, "hosts": hosts}
    # A SAVE OVER AN EXISTING ITEM MOVES ITS REV ON (issue 100): a one-time
    # reveal link is bound to the rev it was made for, and a rev that went
    # back to an old number could let a stale link show a newer value.
    _prev = store.get(name)
    if isinstance(_prev, dict) and "rev" in _prev:
        try:
            ent["rev"] = int(_prev.get("rev") or 0) + 1
        except (TypeError, ValueError):
            pass
    # An explicit origin list, when the caller has one, is what the fill path
    # binds to. Without it the origins are derived from the hosts as https://
    # <host>, which is the safe reading: a plain-http page or another port is
    # not the site the credential was saved for.
    want = [str(o).strip().rstrip("/").lower() for o in (origins or [])
            if str(o).strip()]
    if want:
        ent["origins"] = want
    store[name] = ent
    # ONE PLACE, AT THE WRITE (main 12-16): nothing is stored without being
    # registered, so no caller - a tool, an import, a migration - can walk
    # through a window between the write and the registration. Registration
    # before the write: a value registered and not stored only over-masks.
    _register(value)
    _write(store)


# ---- generated passwords (issue 100, piece 2) ---------------------------
# A password Solus makes for him goes straight into this store and is shown
# to him once, on a one-time page (consent kind "reveal"). The model is told
# the NAME and nothing else, exactly as for a secret he typed himself.

_GEN_LOWER = "abcdefghijkmnopqrstuvwxyz"
_GEN_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_GEN_DIGIT = "23456789"
_GEN_SYMBOL = "-_.!@#%+="
_GEN_MIN = 12
_GEN_MAX = 128


def _new_password(length: int) -> str:
    """A random password from the stdlib CSPRNG with at least one lowercase
    letter, uppercase letter, digit and symbol. Look-alikes (0/O, 1/l/I) are
    left out because he may have to type it on a phone."""
    import secrets as _rand
    classes = (_GEN_LOWER, _GEN_UPPER, _GEN_DIGIT, _GEN_SYMBOL)
    alphabet = "".join(classes)
    chars = [_rand.choice(c) for c in classes]
    chars += [_rand.choice(alphabet) for _ in range(length - len(chars))]
    # a Fisher-Yates shuffle on the CSPRNG, so the guaranteed four are not
    # always at the front
    for i in range(len(chars) - 1, 0, -1):
        j = _rand.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def generate(name: str, hosts=None, origins=None, length: int = 24) -> dict:
    """Make a new password for NAME and store it. Returns metadata only.

    A new item needs hosts (the same rule as save). An existing item is a
    CHANGE: its value is replaced and the old one is gone from the store; its
    hosts, origins, kind and any other keys stay unless new hosts are given
    (new hosts replace hosts and origins only; origins always-allowed by tap
    stay either way, until he revokes them).
    Every write bumps `rev`, which is what a one-time reveal page is bound
    to, so a link opened after a second change shows nothing.

    The value is never in the return: {"name", "hosts", "rev", "changed"}."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", name or ""):
        raise SecretError("bad name")
    try:
        length = int(length or 24)
    except (TypeError, ValueError):
        raise SecretError("length must be a whole number")
    if length < max(_GEN_MIN, REDACT_MIN) or length > _GEN_MAX:
        raise SecretError(f"length must be between "
                          f"{max(_GEN_MIN, REDACT_MIN)} and {_GEN_MAX}")
    new_hosts = [str(h).strip().lower().lstrip("*.") for h in hosts or []
                 if str(h).strip()]
    store = dict(_load())
    old = store.get(name)
    changed = isinstance(old, dict) and "value" in old
    if changed:
        ent = {k: v for k, v in old.items()}
        if new_hosts:
            ent["hosts"] = new_hosts
            want = [str(o).strip().rstrip("/").lower()
                    for o in (origins or []) if str(o).strip()]
            if want:
                ent["origins"] = want
            else:
                ent.pop("origins", None)
    else:
        if not new_hosts:
            raise SecretError("list at least one host")
        ent = {"hosts": new_hosts}
        want = [str(o).strip().rstrip("/").lower() for o in (origins or [])
                if str(o).strip()]
        if want:
            ent["origins"] = want
    value = _new_password(length)
    while changed and value == str(old.get("value") or ""):
        value = _new_password(length)        # vanishingly rare, but certain
    try:
        rev = int((old or {}).get("rev") or 0) + 1 if changed else 1
    except (TypeError, ValueError):
        rev = 1
    ent["value"] = value
    ent["rev"] = rev
    ent["generated"] = True
    store[name] = ent
    _register(value)                         # same order as save(): register
    _write(store)                            # first, then write
    return {"name": name, "hosts": list(ent.get("hosts") or []), "rev": rev,
            "changed": bool(changed)}


def rev_of(name: str) -> int:
    ent = _load().get(name)
    if not isinstance(ent, dict):
        return 0
    try:
        return int(ent.get("rev") or 0)
    except (TypeError, ValueError):
        return 0


def reveal_value(name: str, rev: int) -> str | None:
    """The value of NAME, only while its rev is still `rev`.

    FOR THE ONE-TIME REVEAL PAGE ONLY (consent.reveal). Nothing the model can
    reach calls this: it exists so the page can show a generated password
    once, and a link minted before a later change shows nothing at all."""
    ent = _load().get(name)
    if not isinstance(ent, dict) or "value" not in ent:
        return None
    try:
        if int(ent.get("rev") or 0) != int(rev):
            return None
    except (TypeError, ValueError):
        return None
    return str(ent["value"])


# ---- origins allowed by a tap (issue 100, piece 1) ----------------------
# When a fill asks for an item on a site it is not saved for, vaultgate sends
# the owner a one-time /c/ link. "Always allow" lands here: the origin is
# kept under the item's "granted" key, apart from its saved origins, with the
# consent gate that granted it and when. It is visible (granted_of, listing's
# allowed_by_tap, browser_vault list) and revocable (revoke_origin). Nothing
# the model can call adds one: only consent.resolve on the owner's tap does.

def _norm_origin(origin) -> str:
    return str(origin or "").strip().rstrip("/").lower()


def granted_of(name: str) -> list[dict]:
    """The origins the owner always-allowed for NAME by tap, each as
    {"origin", "gate", "at"}. Never the value."""
    ent = _load().get(name)
    if not isinstance(ent, dict):
        return []
    out = []
    for g in ent.get("granted") or []:
        if isinstance(g, dict) and g.get("origin"):
            out.append({"origin": _norm_origin(g.get("origin")),
                        "gate": str(g.get("gate") or ""),
                        "at": g.get("at")})
    return out


def granted_origins(name: str) -> list[str]:
    return [g["origin"] for g in granted_of(name)]


def grant_origin(name: str, origin: str, gate_id: str = "") -> bool:
    """Record ORIGIN as always allowed for NAME. Called by consent.resolve
    when the owner taps Always allow, and from nowhere the model reaches.
    False when the item is gone or the origin is not http(s)."""
    import time as _t
    have = _norm_origin(origin)
    if not have.startswith(("http://", "https://")):
        return False
    store = dict(_load())
    ent = store.get(name)
    if not isinstance(ent, dict) or "value" not in ent:
        return False
    ent = dict(ent)
    kept = [g for g in (ent.get("granted") or [])
            if isinstance(g, dict) and _norm_origin(g.get("origin")) != have]
    kept.append({"origin": have, "gate": str(gate_id or ""),
                 "at": round(_t.time(), 3)})
    ent["granted"] = kept
    store[name] = ent
    _write(store)
    return True


def revoke_origin(name: str, origin: str) -> bool:
    """Take an always-allowed origin off NAME. True when one was removed.
    Only narrows: an origin the item was SAVED for is not touched here."""
    have = _norm_origin(origin)
    store = dict(_load())
    ent = store.get(name)
    if not isinstance(ent, dict):
        return False
    old = [g for g in (ent.get("granted") or []) if isinstance(g, dict)]
    kept = [g for g in old if _norm_origin(g.get("origin")) != have]
    if len(kept) == len(old):
        return False
    ent = dict(ent)
    if kept:
        ent["granted"] = kept
    else:
        ent.pop("granted", None)
    store[name] = ent
    _write(store)
    return True


def approved_value(name: str) -> str:
    """The value of NAME with no origin check.

    FOR vaultgate.value_for ONLY, and only after it has consumed a one-time
    approval the owner gave on the /c/ page for exactly this item on exactly
    this origin (consent.consume, single use). Nothing else may call it: every
    other path goes through resolve_origin, which checks the origin."""
    ent = _load().get(name)
    if not isinstance(ent, dict) or "value" not in ent:
        raise SecretError(f"no secret named {name}")
    return str(ent["value"])


def delete(name: str) -> bool:
    store = dict(_load())
    if name not in store:
        return False
    del store[name]
    _write(store)
    return True


# Two numbers, two meanings, and they are not the same number (main 12-16).
#
# SCRUB_MIN is what scrub() replaces when it runs in a process that has called
# configure(): 4 characters, measured. That is a best effort inside one
# process, not a promise about the box.
#
# REDACT_MIN is the length below which protection is not reliable ANYWHERE,
# and it is the number everything else must use. The measured table on current
# main: 1-3 are never masked; 4-7 are masked only by scrub(), so only in a
# process that configured the store, and not at all in one that did not; 8-9
# are registered and masked everywhere. So 8 is the threshold, and a stored
# value shorter than it may be protected or exposed depending on which process
# prints it.
SCRUB_MIN = 4
REDACT_MIN = 8


def short_values(limit: int = REDACT_MIN) -> int:
    """How many stored secrets are shorter than the redaction filter masks.

    A COUNT, NEVER A NAME (main 12-16): this is reported in doctor's normal
    output, the CLI dispatch does not check operator identity, and stdout or
    JSON can be captured or forwarded - so the output cannot be assumed private
    to the operator, and the name of a secret is itself information about what
    the person has.
    """
    n = 0
    for entry in _load().values():
        if not isinstance(entry, dict):
            continue
        value = str(entry.get("value") or "")
        if value and len(value) < limit:
            n += 1
    return n


def listing() -> list[dict]:
    """Names and hosts only, plus the origins he always-allowed by tap
    (allowed_by_tap) when there are any, so that permission is never
    invisible."""
    out = []
    for n, e in sorted(_load().items()):
        if not isinstance(e, dict):
            continue
        row = {"name": n, "hosts": list(e.get("hosts") or [])}
        tap = granted_origins(n)
        if tap:
            row["allowed_by_tap"] = tap
        out.append(row)
    return out
