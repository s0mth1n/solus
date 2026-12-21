"""Google account access for the mail, calendar, Drive and Docs tools.

One OAuth grant covers all of them: this module owns the credential, the
token exchange and the HTTP call, so gmail.py, gcal.py, gdrive.py and
gdocs.py never touch Google's auth surface themselves.

The credential is three model-blind secrets, written by the app's key entry
(solus/secrets.py) and read through secrets.resolve, so a value never enters
a prompt, a tool result, a trace or a log:

    GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET   the OAuth client (Desktop app)
    GOOGLE_REFRESH_TOKEN                     his consent, offline access

Each secret must allow the hosts it is used on: oauth2.googleapis.com for the
token exchange, gmail.googleapis.com and www.googleapis.com for the APIs. A
secret saved for the wrong host is refused here with the reason, instead of
being sent somewhere it was not allowed.

Ported from taylorwilsdon/google_workspace_mcp (MIT, Copyright (c) Taylor
Wilsdon), auth/google_auth.py and core/utils.py: the refresh-then-retry shape
of a call, the one-refresh-on-401 recovery, and the plain refusal wording.
google-api-python-client and pytz are replaced by httpx and the standard
library, which this repo already ships.
"""
from __future__ import annotations

import asyncio
import re
import time
import urllib.parse

import httpx

from . import netpolicy, secrets

TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1"
CALENDAR_API = "https://www.googleapis.com/calendar/v3"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DOCS_API = "https://docs.googleapis.com/v1"

# the scopes the tools need; named in the setup message so he grants them once.
# Drive and Docs are read-only: nothing in Solus writes, moves or shares a
# file, so it asks for the narrowest grant that reads one.
SCOPES = ("https://www.googleapis.com/auth/gmail.modify "
          "https://www.googleapis.com/auth/calendar "
          "https://www.googleapis.com/auth/drive.readonly "
          "https://www.googleapis.com/auth/documents.readonly")

# What a write needs on top of the read grant. documents lets Solus create
# and edit a Doc; drive.file is the narrow Drive scope - only files Solus
# creates, or files he opens with it. Nothing wider, ever: a tool that writes
# must not be able to read his whole Drive.
# a tuple, not one long string: " ".join over a string would space out every
# character and the link would ask Google for nonsense scopes
WRITE_SCOPES = ("https://www.googleapis.com/auth/documents",
                "https://www.googleapis.com/auth/drive.file")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"


# the secret names, in the order the setup message lists them
CLIENT_ID = "GOOGLE_CLIENT_ID"
CLIENT_SECRET = "GOOGLE_CLIENT_SECRET"
REFRESH_TOKEN = "GOOGLE_REFRESH_TOKEN"
NAMES = (CLIENT_ID, CLIENT_SECRET, REFRESH_TOKEN)

# where each secret is read for; a secret saved for another host is refused
_HOSTS = {CLIENT_ID: TOKEN_URL, CLIENT_SECRET: TOKEN_URL,
          REFRESH_TOKEN: TOKEN_URL}

_RETRY_STATUS = (429, 500, 502, 503, 504)
_TIMEOUT = 30.0          # one attempt, inside the deadline below

# How long one Google call may take, retries and the token exchange
# included. A call that has not answered by then is cut off and comes back
# as GoogleTimeout, so a stalled Google ends the turn in words instead of
# leaving him looking at a reaction with nothing behind it (live 12-16:
# mail_send sat 25 seconds with no message, no error and no card).
DEADLINE = 12.0

# a download is one long transfer rather than a hang-prone request: an
# export or a PDF gets its own, longer deadline
DOWNLOAD_DEADLINE = 30.0

_token: dict = {}          # {"value": str, "expires": float, "scope": str}
_lock = asyncio.Lock()


class GoogleError(Exception):
    """A refusal that is safe to show the model: no secret, no traceback."""

    def __init__(self, msg: str):
        super().__init__(msg)
        self.msg = msg


class GoogleTimeout(GoogleError):
    """Google did not answer inside the deadline.

    A separate type because the words that follow depend on what was being
    done: a read can say nothing was read, a send cannot say whether it went
    out. tools.py turns this into the sentence the model reads.
    """

    def __init__(self, msg: str = "", seconds: float = 0.0):
        super().__init__(msg or f"Google did not answer within {seconds:g} "
                                "seconds.")
        self.seconds = seconds


def _stored() -> set:
    return {str(e.get("name")) for e in secrets.listing()}


def missing() -> list:
    """The secret names that are not stored yet, in setup order."""
    have = _stored()
    return [n for n in NAMES if n not in have]


def ready() -> bool:
    return not missing()


def require() -> None:
    """Refuse in one sentence, naming every secret that is missing, before
    any call is attempted.

    A read with no credential is a setup question, not a Google error, and
    it must never become a raw "GoogleError: no secret named ..." in front
    of him, nor a web search for his own files. Every Google tool calls this
    first, so all four rows answer the same way."""
    if missing():
        raise GoogleError(setup_hint())


def _value(name: str) -> str:
    """One secret's value, or a refusal naming what to add and where."""
    url = _HOSTS[name]
    try:
        out = secrets.resolve("{{secret:%s}}" % name, url)
    except secrets.SecretError as e:
        raise GoogleError(
            f"{e}. Add {name} in the app's key entry, allowed for "
            f"{netpolicy.host_of(url)}.") from None
    if not out or out.startswith("{{"):
        raise GoogleError(
            f"no secret named {name}. Add it in the app's key entry, "
            f"allowed for {netpolicy.host_of(url)}.")
    return out


def setup_hint() -> str:
    """What the owner must add, by name only, for Google to work."""
    miss = missing()
    if not miss:
        return ""
    return ("Google is not connected: add " + ", ".join(miss)
            + " in the app's key entry (Desktop-app OAuth client, refresh "
              "token with offline access), allowed for "
              "oauth2.googleapis.com, gmail.googleapis.com, "
              "www.googleapis.com and docs.googleapis.com. Scopes: " + SCOPES)


def setup_refusal() -> str:
    """The setup hint as a TOOL RESULT (main 12-21).

    "error:" first, because every reader of a tool result decides by that
    marker: the audit row's ok flag, the claim check, and the model's own
    instructions. As a plain sentence the row said ok, the claim check had
    nothing to refuse, and a read that never ran was reported to the owner as
    an empty answer - "no calendar events" beside "Google is not connected".
    """
    hint = setup_hint()
    return ("error: " + hint) if hint else ""


def granted() -> set:
    """The scopes the token in hand was actually issued for."""
    return {x for x in str(last_scope() or "").split() if x}


def can_write() -> bool:
    """True only when the token can honour a Doc write. A tool must ask this
    before it calls, so he never gets a 403 dressed up as a failure."""
    return "https://www.googleapis.com/auth/documents" in granted()


def consent_url(redirect: str = "http://localhost") -> str:
    """The link he clicks to grant the write scopes.

    An installed-app client has no redirect host we own, so this lands on
    localhost and the browser shows a page that will not load: the `code=` in
    that address bar is what he sends back. Stated plainly in
    `write_refusal`, because a link whose next step is unexplained is a dead
    end he has to debug.
    """
    try:
        client_id = _value(CLIENT_ID)
    except GoogleError:
        return ""          # nothing to build a link from: the hint says why
    q = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": " ".join(WRITE_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
    })
    return f"{AUTH_URL}?{q}"


def write_refusal(what: str = "writing to a Doc") -> str:
    """The one line a write tool says instead of calling Google on a token
    that cannot honour it."""
    if can_write():
        return ""
    link = consent_url()
    if not link:
        return setup_hint()
    return (f"{what} needs one more permission. Open this link, approve it, "
            f"then send me the code from the address bar:\n{link}\n"
            f"(The page it lands on will not load. That is expected: the "
            f"code is in the address bar.)")


# A Google consent code: `4/0A...` in the address bar, bare or after
# `code=`, and URL-encoded as `4%2F0A...` when it is copied whole.
_CODE_RE = re.compile(r"(?:[?&#]code=|\bcode\s*[:=]\s*)?"
                      r"(4(?:/|%2F)0[A-Za-z0-9._%\-]{20,})")


def find_code(text: str) -> str:
    """The consent code inside what he pasted, or "". Never logged."""
    m = _CODE_RE.search(str(text or ""))
    if not m:
        return ""
    return urllib.parse.unquote(m.group(1))


def strip_code(text: str) -> str:
    """The same message with the code taken out, for storage."""
    return _CODE_RE.sub("[code]", str(text or "")).strip()


# the words that carry no request: a message made only of these, once the
# code is gone, was only the code
_FILLER = {"here", "is", "the", "this", "that", "my", "code", "codes", "ok",
           "okay", "thanks", "thank", "you", "done", "pasted", "paste",
           "from", "address", "bar", "it", "s", "and", "also", "so", "got",
           "have", "i", "we", "all", "set", "approved", "granted", "sent"}


def _bare(word: str) -> str:
    return word.strip(" :;,.!?-()[]\"'").lower()


def split_code(text: str) -> tuple:
    """(the code, the rest of the message).

    A message that carries the code and a request keeps the request: only the
    code, the label in front of it and a copied URL's leftover query string
    are taken out. If nothing but filler is left, the message was only the
    code and the rest is "".
    """
    text = str(text or "")
    code = find_code(text)
    if not code:
        return "", text
    rest = _CODE_RE.sub(" ", text)
    # a pasted address bar leaves the query string behind
    rest = re.sub(r"[?&#]*(?:scope|authuser|prompt|access_type|hd|"
                  r"include_granted_scopes)=[^\s&]*", " ", rest, flags=re.I)
    rest = re.sub(r"\b(?:here(?:'s| is)|this is)?\s*the?\s*codes?\b\s*"
                  r"[:=]?\s*", " ", rest, flags=re.I)
    rest = " ".join(rest.split()).strip(" :;,.!?-")
    words = rest.split()
    while words and (_bare(words[0]) in _FILLER or not _bare(words[0])):
        words.pop(0)
    if not words or all(_bare(w) in _FILLER for w in words):
        return code, ""
    return code, " ".join(words)


async def _token_post(body: dict) -> tuple:
    """One POST to the token endpoint. The seam a test patches."""
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        r = await client.post(TOKEN_URL, data=body)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


async def exchange_code(code: str, redirect: str = "http://localhost") -> str:
    """Trade the one-time consent code for a refresh token and store it.

    The code is a credential for that moment: it is registered for redaction
    before anything else runs, it is never traced, and it is never echoed back
    - not in the success line, not in an error, not in a log.
    """
    from . import redact as _redact
    code = str(code or "").strip()
    if not code:
        raise GoogleError("no code in that message: paste the `code=` value "
                          "from the address bar of the page the link opened.")
    _redact.register_secret(code)
    body = {"client_id": _value(CLIENT_ID),
            "client_secret": _value(CLIENT_SECRET),
            "code": code, "grant_type": "authorization_code",
            "redirect_uri": redirect}
    status, data = await _token_post(body)
    if status != 200:
        # the code itself never appears in the refusal
        reason = str(data.get("error") or "")[:60] or f"HTTP {status}"
        raise GoogleError("Google refused that code (" + reason + "). Open "
                          "the link again and paste the new one.")
    token = str(data.get("refresh_token") or "")
    if not token:
        raise GoogleError("Google returned no refresh token. The link has to "
                          "be opened with the consent prompt, and the account "
                          "must not have already granted these scopes.")
    from . import secrets as _secrets
    _secrets.save(REFRESH_TOKEN, token, [TOKEN_URL])
    _redact.register_secret(token)
    reset()
    granted_now = " ".join(sorted(granted()))
    return ("Connected. Google granted: " + (granted_now or "the scopes asked")
            + (". I can create a Doc now." if can_write() else
               ". It did not include the Doc write scope, so creating one "
               "will still refuse."))


async def _post_token(client: httpx.AsyncClient) -> dict:
    body = {"client_id": _value(CLIENT_ID),
            "client_secret": _value(CLIENT_SECRET),
            "refresh_token": _value(REFRESH_TOKEN),
            "grant_type": "refresh_token"}
    r = await client.post(TOKEN_URL, data=body)
    if r.status_code in (400, 401):
        # invalid_grant is the one the owner can act on: the consent is gone
        try:
            err = (r.json() or {}).get("error", "")
        except ValueError:
            err = ""
        if err == "invalid_grant":
            raise GoogleError(
                "Google refused the stored refresh token (invalid_grant): "
                "the consent was revoked or expired. Re-run the Google "
                "setup and store a new " + REFRESH_TOKEN + ".")
        raise GoogleError(
            f"Google refused the client credential ({r.status_code} "
            f"{err or 'no error code'}). Check {CLIENT_ID} and "
            f"{CLIENT_SECRET}.")
    if r.status_code >= 400:
        raise GoogleError(f"the Google token endpoint answered "
                          f"{r.status_code}.")
    try:
        return r.json() or {}
    except ValueError:
        raise GoogleError("the Google token endpoint sent no JSON.") from None


async def access_token(force: bool = False) -> str:
    """A live access token, refreshed only when the cached one is spent."""
    now = time.time()
    if not force and _token.get("value") and _token.get("expires", 0) > now:
        return _token["value"]
    async with _lock:
        if not force and _token.get("value") \
                and _token.get("expires", 0) > time.time():
            return _token["value"]
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            data = await _post_token(client)
        tok = str(data.get("access_token") or "")
        if not tok:
            raise GoogleError("the Google token endpoint returned no "
                              "access token.")
        try:
            ttl = float(data.get("expires_in") or 0)
        except (TypeError, ValueError):
            ttl = 0.0
        # a minute of slack: a token that expires mid-call is a 401 for a
        # call that was allowed a moment ago
        _token.update(value=tok, expires=time.time() + max(ttl - 60, 30),
                      scope=str(data.get("scope") or ""))
        return tok


def last_scope() -> str:
    """The scopes the last token was issued for (for the setup check)."""
    return str(_token.get("scope") or "")


def reset() -> None:
    """Forget the cached token (tests, and after a credential change)."""
    _token.clear()


async def _sleep_for(r: httpx.Response, attempt: int) -> None:
    wait = 0.0
    ra = r.headers.get("Retry-After")
    if ra:
        try:
            wait = float(ra)
        except ValueError:
            wait = 0.0
    if not wait:
        wait = 0.5 * (2 ** attempt)
    await asyncio.sleep(min(wait, 5.0))


async def call(method: str, url: str, *, params: dict | None = None,
               json: dict | None = None, headers: dict | None = None,
               content: bytes | None = None,
               expect: tuple = (200, 201, 204)) -> dict:
    """One Google API call, cut off at DEADLINE (see `_call` for the rest).

    `content` is the raw body for an upload: a file's bytes, already framed
    as multipart/related when the metadata rides with it.
    """
    try:
        return await asyncio.wait_for(
            _call(method, url, params=params, json=json, headers=headers,
                  content=content, expect=expect), DEADLINE)
    except asyncio.TimeoutError:
        raise GoogleTimeout(seconds=DEADLINE) from None


async def _call(method: str, url: str, *, params: dict | None = None,
                json: dict | None = None, headers: dict | None = None,
                content: bytes | None = None,
                expect: tuple = (200, 201, 204)) -> dict:
    """One Google API call: allow-listed host, bearer token, bounded retries.

    A 401 forces one token refresh and one retry, because a token can be
    revoked between the exchange and the call. 429 and 5xx are retried with
    the server's own Retry-After when it sends one; a 4xx is the answer and
    comes back as a plain refusal.
    """
    why = netpolicy.blocked(url)
    if why:
        raise GoogleError(f"not called: {why}.")
    refreshed = False
    last = ""
    for attempt in range(3):
        tok = await access_token(force=refreshed and attempt > 0)
        hdr = {"Authorization": f"Bearer {tok}"}
        hdr.update(headers or {})
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                r = await client.request(method, url, params=params,
                                         json=json, headers=hdr,
                                         content=content)
        except httpx.HTTPError as e:
            last = f"{type(e).__name__}: {e}"
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            raise GoogleError(f"Google could not be reached ({last[:120]})."
                              ) from None
        if r.status_code == 401 and not refreshed:
            refreshed = True
            continue
        if r.status_code in _RETRY_STATUS and attempt < 2:
            last = f"{r.status_code}"
            await _sleep_for(r, attempt)
            continue
        if r.status_code not in expect and r.status_code >= 400:
            raise GoogleError(_refusal(r))
        if r.status_code == 204 or not (r.content or b"").strip():
            return {}
        try:
            return r.json() or {}
        except ValueError:
            raise GoogleError(
                f"Google answered {r.status_code} with no JSON.") from None
    raise GoogleError(f"Google kept failing ({last}); nothing was changed.")


async def fetch_bytes(url: str, *, params: dict | None = None,
                      headers: dict | None = None,
                      expect: tuple = (200,)) -> bytes:
    """One Google download, cut off at DOWNLOAD_DEADLINE."""
    try:
        return await asyncio.wait_for(
            _fetch_bytes(url, params=params, headers=headers, expect=expect),
            DOWNLOAD_DEADLINE)
    except asyncio.TimeoutError:
        raise GoogleTimeout(seconds=DOWNLOAD_DEADLINE) from None


async def _fetch_bytes(url: str, *, params: dict | None = None,
                       headers: dict | None = None,
                       expect: tuple = (200,)) -> bytes:
    """One Google download, on the same credential as `call`.

    An export or a media download is not JSON, so the body comes back as
    bytes; everything else is `call`'s: the allow-listed host, the bearer
    token, one refresh on a 401, bounded retries on 429 and 5xx, and a 4xx
    turned into a plain refusal rather than a traceback.
    """
    why = netpolicy.blocked(url)
    if why:
        raise GoogleError(f"not called: {why}.")
    refreshed = False
    last = ""
    for attempt in range(3):
        tok = await access_token(force=refreshed and attempt > 0)
        hdr = {"Authorization": f"Bearer {tok}"}
        hdr.update(headers or {})
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                r = await client.request("GET", url, params=params,
                                         headers=hdr)
        except httpx.HTTPError as e:
            last = f"{type(e).__name__}: {e}"
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            raise GoogleError(f"Google could not be reached ({last[:120]})."
                              ) from None
        if r.status_code == 401 and not refreshed:
            refreshed = True
            continue
        if r.status_code in _RETRY_STATUS and attempt < 2:
            last = f"{r.status_code}"
            await _sleep_for(r, attempt)
            continue
        if r.status_code not in expect and r.status_code >= 400:
            raise GoogleError(_refusal(r))
        return r.content or b""
    raise GoogleError(f"Google kept failing ({last}); nothing was downloaded.")


def _retry_after_s(r) -> int:
    """Retry-After in whole seconds, or 0 when the header is absent or not
    a number. A date form is read as a wait from now."""
    try:
        raw = (r.headers.get("retry-after") or "").strip()
    except Exception:
        return 0
    if not raw:
        return 0
    try:
        return max(0, int(float(raw)))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        import datetime as _dt
        when = parsedate_to_datetime(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=_dt.timezone.utc)
        return max(0, int((when - _dt.datetime.now(_dt.timezone.utc))
                          .total_seconds()))
    except Exception:
        return 0


def _refusal(r: httpx.Response) -> str:
    """A 4xx turned into the one line the model (and he) can act on."""
    code, reason, msg = r.status_code, "", ""
    try:
        err = (r.json() or {}).get("error") or {}
        if isinstance(err, dict):
            code = int(err.get("code") or code)
            reason = str(err.get("status") or "")
            msg = str(err.get("message") or "")
            errs = err.get("errors") or []
            if isinstance(errs, list) and errs and isinstance(errs[0], dict):
                reason = reason or str(errs[0].get("reason") or "")
    except (ValueError, TypeError):
        pass
    tail = (msg or reason or r.reason_phrase or "")[:160]
    if code == 403 and ("insufficient" in reason.lower()
                        or "scope" in msg.lower()):
        return (f"Google refused it (403): this grant does not cover that. "
                f"The token needs these scopes: {SCOPES}. {tail}").strip()
    if code == 404:
        return f"Google has no such item (404). {tail}".strip()
    if code == 429:
        # a 429 usually carries Retry-After: state the interval Google
        # itself asked for, and say nothing about time when it did not
        wait = _retry_after_s(r)
        return ("Google is rate limiting this account right now (429)."
                + (f" It asked for {wait} seconds." if wait else ""))
    return f"Google refused it ({code}{' ' + reason if reason else ''}): {tail}"

async def connect(args, ctx=None, app=None) -> str:
    """The tool the front calls with the pasted code."""
    return await exchange_code(str((args or {}).get("code") or ""))
