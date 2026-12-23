"""A second factor for the actions that cannot be taken back (row 56).

WHAT THIS IS FOR. A card in the chat is a tap in the same conversation that
asked for the command, and that conversation is exactly what a prompt-injected
page controls. For a delete that cannot be undone, a tap is therefore not
consent: the thing that asked can also press the button. This module adds the
one step that a conversation cannot produce for itself - a code from an
authenticator app on a device he holds.

THE FACTOR IS TOTP (RFC 6238, HMAC-SHA1, 6 digits, 30-second step). It is the
narrowest real option: WebAuthn needs a client, a relying party and browser
support, and buys the same guarantee at many times the surface; a code in the
chat would be a code the chat can read.

WHY THERE IS NO "REPLY WITH THE CODE" PATH (12-17). The obvious answer to a
card that cannot be answered is to let him type the code into the chat. That
would hand the factor to the thing it exists to stop: the code would be a
message in the same conversation that asked for the command, which is exactly
the conversation a prompt-injected page controls, and the page can type there
too. So a box with no page to enter the code on refuses the delete before a
card is offered (agent._factor_for) instead of offering an answer that cannot
be given. If that box ever gets a public origin, the page becomes reachable
and nothing else changes.

WHAT THE APP MAY AND MAY NOT DO. It holds the seed, because a verifier must.
It never produces a code for him: there is no function here that returns a
code to the model, to a tool, or to the chat, and `uri()` (the enrolment
secret) is reachable only from the enrolment page. The seed is stored in the
encrypted secret store, never in the transcript.

PRIOR ART: zeroclaw-labs/zeroclaw crates/zeroclaw-security/src/security/otp.rs
(HEAD, read 12-17). Taken: the 6-digit SHA1 TOTP, the +/-1 step skew window,
rejecting a replayed code inside its validity window (RFC 6238 5.2), the
constant-time compare, and the otpauth:// URI shape. Changed: their replay
cache is an in-memory map that dies with the process, so a restart re-opens
the window - here the last accepted step is in the store and survives; they
have no attempt cap, and this does; the seed lives in the existing encrypted
secret store instead of a separate encrypted file. Left behind: their config
schema and secret file plumbing, and estop.rs's stop machinery, which is the
half of row 56 that already landed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets as _pysecrets
import struct
import time
import urllib.parse

STEP = 30               # seconds per code
DIGITS = 6
SKEW = 1                # one step either side, for a slow clock
ATTEMPTS = 5            # wrong codes before the door closes for a while
LOCKOUT = 600           # seconds

_SEED_FILE = "second_factor.seed"
_ISSUER = "Solus"
_ACCOUNT = "owner"

_KV_LAST_STEP = "second_factor:last_step"
_KV_FAILS = "second_factor:failures"

# THE SEED IS A FILE, NOT A SECRET-STORE ENTRY. stick/secrets.py is
# deliberately write-only: its values are substituted into an outbound request
# for a named host and no call returns one. A verifier has to READ its own
# seed, so putting it there would need an accessor that breaks that promise
# for every secret in the store. One 0600 file holds this one value instead,
# and it is the only thing in the tree that reads it.
_PATH: list = [""]


class FactorError(Exception):
    """The factor cannot be used, with the reason to say out loud."""


def configure(data_dir: str) -> None:
    _PATH[0] = os.path.join(str(data_dir or "."), _SEED_FILE)


def _seed_path() -> str:
    if not _PATH[0]:
        raise FactorError("the second factor is not configured")
    return _PATH[0]


def enrolled() -> bool:
    """Whether an authenticator has been set up at all."""
    try:
        return os.path.exists(_seed_path())
    except FactorError:
        return False


def _seed() -> bytes:
    try:
        with open(_seed_path(), "r", encoding="ascii") as fh:
            b32 = fh.read().strip()
    except OSError:
        raise FactorError("no authenticator is enrolled") from None
    if not b32:
        raise FactorError("no authenticator is enrolled")
    pad = "=" * (-len(b32) % 8)
    try:
        return base64.b32decode(b32 + pad)
    except Exception:                      # noqa: BLE001 - a corrupt seed
        raise FactorError("the enrolled authenticator seed cannot be read") \
            from None


def _write_seed(b32: str) -> None:
    path = _seed_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(b32)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def enrol() -> str:
    """Create the seed if there is none, and return the otpauth:// URI.

    Idempotent on purpose: re-opening the enrolment page must show the SAME
    seed, because a seed shown once and lost would lock him out of every gated
    action for good. The page is the only caller; nothing here hands the URI
    to a tool or to the chat.
    """
    if not enrolled():
        raw = _pysecrets.token_bytes(20)
        _write_seed(base64.b32encode(raw).decode().rstrip("="))
    return uri()


def uri() -> str:
    """The otpauth:// URI for his authenticator app. Enrolment page only."""
    b32 = base64.b32encode(_seed()).decode().rstrip("=")
    label = urllib.parse.quote(f"{_ISSUER}:{_ACCOUNT}")
    q = urllib.parse.urlencode({"secret": b32, "issuer": _ISSUER,
                                "algorithm": "SHA1", "digits": DIGITS,
                                "period": STEP})
    return f"otpauth://totp/{label}?{q}"


# ---------- the code ----------

def code_at(seed: bytes, counter: int, digits: int = DIGITS) -> str:
    """The code for one time step. Used by verify and by the tests; never
    returned to a caller that could show it to him."""
    mac = hmac.new(seed, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    val = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(val % (10 ** digits)).zfill(digits)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _kv(store, key, default=""):
    try:
        got = store.kv_get(key)
    except Exception:                      # noqa: BLE001
        return default
    return default if got in (None, "") else got


def _kvset(store, key, value) -> None:
    try:
        store.kv_set(key, str(value))
    except Exception:                      # noqa: BLE001
        pass


def locked_out(store, now: float | None = None) -> int:
    """Seconds left on the lockout, or 0. A code guessed at without limit is
    a million-in-ten-minutes lottery, so wrong answers close the door."""
    now = time.time() if now is None else now
    try:
        fails, until = [float(x) for x in
                        str(_kv(store, _KV_FAILS, "0:0")).split(":", 1)]
    except ValueError:
        return 0
    return max(0, int(until - now))


def verify(store, code: str, now: float | None = None) -> tuple[bool, str]:
    """(ok, why). A code works once, and only inside its window.

    The replay guard is the store's last accepted step, not a cache: a code
    that worked before a restart must not work after it.
    """
    now = time.time() if now is None else now
    if store is None:
        # the replay guard is the store's last accepted step; without one a
        # code could be used again and again, so there is no verification
        return False, "the second factor cannot be checked here"
    left = locked_out(store, now)
    if left:
        return False, f"too many wrong codes. Try again in {left // 60 + 1} min."
    code = "".join(str(code or "").split())
    if len(code) != DIGITS or not code.isdigit():
        _fail(store, now)
        return False, f"that is not a {DIGITS}-digit code"
    try:
        seed = _seed()
    except FactorError as e:
        return False, str(e)
    counter = int(now // STEP)
    last = int(float(_kv(store, _KV_LAST_STEP, "0") or 0))
    for c in (counter - SKEW, counter, counter + SKEW):
        if c <= last:
            continue                       # this step was already spent
        if _same(code_at(seed, c), code):
            _kvset(store, _KV_LAST_STEP, c)
            _kvset(store, _KV_FAILS, "0:0")
            return True, ""
    _fail(store, now)
    return False, "that code did not work"


def _fail(store, now: float) -> None:
    try:
        fails = int(str(_kv(store, _KV_FAILS, "0:0")).split(":", 1)[0])
    except ValueError:
        fails = 0
    fails += 1
    until = now + LOCKOUT if fails >= ATTEMPTS else 0
    _kvset(store, _KV_FAILS, f"{fails}:{until}")


# ---------- which actions need it ----------

def gates(cmd: str, data_dir: str = "./data") -> bool:
    """Whether this command is a delete that cannot be undone.

    Narrow on purpose: a recursive or forced delete whose targets are not the
    scratch folder. Clearing scratch is routine and stays cardless, and a
    factor that fires every day is answered without being read. A delete the
    classifier already refuses (block) is never offered, so it never reaches
    here.
    """
    from . import risk
    cmd = str(cmd or "")
    if not risk._rm_blocked(cmd) and not any(
            p.search(cmd) for p in risk.HIGH_PATTERNS):
        return False
    if not risk.HIGH_PATTERNS[0].search(cmd):
        # only the rm shapes: a `find -delete` outside the folder is already
        # refused or carded as the destructive thing it is, and widening this
        # list is how a factor stops being rare
        return False
    return not risk._rm_in_scratch(cmd, data_dir)


def enrol_link(app) -> str:
    """A fresh one-time enrolment page, or "" when pages are not configured.

    One tap from the refusal line: the line he reads when a delete is refused
    because he never enrolled carries this link, so the answer to "what do I
    do" is in the same message.
    """
    from . import consent
    if not consent.configured():
        return ""
    gate = consent.open_gate(
        "factor_enrol",
        "Set up the authenticator Solus asks for before a delete that cannot "
        "be undone.", risk="low")
    return str(gate.get("link") or "")
