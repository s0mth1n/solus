"""One authenticated POST /hook, ported from Hermes' webhook adapter.

The order is the whole of it, and it is Hermes' order (gateway/platforms/
webhook.py at e84079c3, _handle_webhook and _read_authenticated_body):
path, then method, then the body cap checked before reading and again after
reading, then the signature, then the rate limit, then the delivery id,
then dispatch, and only then is the delivery recorded.

Two consequences that are the reason for that order rather than any other:
a bad signature never consumes the rate limit, so a stranger cannot spend
the budget that the real sender needs; and a delivery is acknowledged only
after the work is committed, so a provider retries instead of the event
vanishing. Their test for the first ("invalid signature does not consume
rate limit") came with the port.

THE REPLAY GUARD (12-18, from the port audit). Upstream also carries a family
this port did not take: timestamp freshness, signature pinning, a loopback-host
check, and three spellings of a delivery id. Three of those four are now
answered:

  * timestamp freshness is IN. The timestamp is signed with the body
    (signed_bytes), so a captured delivery cannot be re-dated, and one older or
    newer than HOOK_WINDOW is refused. Before this, the signature covered the
    body alone and the only thing bounding a replay was the store-backed
    dedupe, which is empty after a restart when there is no store.
  * signature pinning is already true here and always was: one header,
    X-Hook-Signature, no alternates. There is nothing to pin.
  * the loopback-host check does not apply. Upstream needs it because a route
    can be pointed at any host and the check decides whether plain http is
    acceptable there. Our server binds 127.0.0.1 by default, the bind is the
    check, and we never read a forwarded header to decide anything, so a proxy
    in front cannot change what we believe about the connection.
  * the three delivery-id spellings stay out: the id we dedupe on is a digest
    of the signed bytes, which a header cannot forge or omit.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from collections import deque

HOOK_MAX_BODY = 256 * 1024     # a hook payload is small; a big one is a lie
HOOK_RATE = 30                 # deliveries per window
HOOK_RATE_WINDOW = 60.0
HOOK_SEEN_TTL = 24 * 3600      # a provider may redeliver for a day
HOOK_WINDOW = 300              # seconds a delivery stays fresh, either way
MAX_HEADER = 32 * 1024

REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 413: "Payload Too Large",
           429: "Too Many Requests", 503: "Service Unavailable"}


class Refused(Exception):
    """The work could not be committed: answer 503 so the sender retries."""


def signed_bytes(timestamp, body: bytes) -> bytes:
    """What the signature covers: the timestamp, a full stop, the raw bytes.

    THE TIMESTAMP HAS TO BE INSIDE THE SIGNATURE. A signature over the body
    alone leaves a captured delivery valid forever: the timestamp header can be
    re-dated and a window that only reads the header never notices. This is the
    construction Stripe and Svix use, and it is the whole of the replay guard -
    the freshness check below is only the clock half of it.
    """
    return str(int(timestamp)).encode() + b"." + (body or b"")


def sign_body(timestamp, body: bytes, secret: str) -> str:
    """The header value a sender puts on a delivery, for a given timestamp."""
    mac = hmac.new(secret.encode("utf-8"), signed_bytes(timestamp, body),
                   hashlib.sha256).hexdigest()
    return "sha256=" + mac


def _as_ts(value):
    """A header value as whole seconds, or None. A float spelling is accepted
    because a sender that formats with `str(time.time())` is not wrong, only
    imprecise."""
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return None


def signature_ok(body: bytes, header: str, secret: str,
                 timestamp=None) -> bool:
    """Hermes' rule, plus the timestamp: a missing or blank secret, a missing
    header or a missing timestamp refuses rather than accepting anything."""
    if not secret or not isinstance(secret, str) or not header:
        return False
    ts = _as_ts(timestamp)
    if ts is None:
        return False
    want = sign_body(ts, body, secret)
    return hmac.compare_digest(want, str(header).strip().lower())


def timestamp_ok(timestamp, now: float | None = None) -> bool:
    """Is this delivery inside HOOK_WINDOW of now, either side?

    Either side because a sender's clock runs ahead as readily as behind, and a
    window that only looks backwards refuses a delivery that is merely early.
    """
    ts = _as_ts(timestamp)
    if ts is None:
        return False
    now = time.time() if now is None else now
    return abs(now - ts) <= HOOK_WINDOW


def delivery_id(body: bytes) -> str:
    """A digest of the signed bytes, never a header id: a header can be
    replayed or omitted, a digest of the signed body cannot (12-16)."""
    return "sha256:" + hashlib.sha256(body or b"").hexdigest()


class HookServer:
    """One endpoint, one secret, one store."""

    def __init__(self, secret: str, on_event, store=None,
                 host: str = "127.0.0.1", port: int = 0, path: str = "/hook",
                 rate: int = HOOK_RATE, mappers=(), names=()):
        self.secret = secret
        self.on_event = on_event
        self.store = store
        self.host = host
        self.port = int(port)
        self.path = path or "/hook"
        self.rate = int(rate)
        # (header name, mapper) pairs: a header names the event and a mapper
        # renders it as a turn, so a second source is a second pair (12-16)
        self.mappers = tuple(mappers)
        # NAMED ROUTES (row 46): POST /hook/<name>, where <name> is one of
        # these. One secret, one server, one rate limit - the name says which
        # source it is, so a second sender is a second name rather than a
        # second port. Empty keeps the old behaviour: one path, no name.
        self.names = tuple(str(n) for n in names)
        self._server = None
        self._hits: deque = deque()
        self._seen: dict = self._load_seen()

    # ---- dedupe ----

    def _load_seen(self) -> dict:
        if not self.store:
            return {}
        try:
            raw = json.loads(self.store.kv_get("hook_seen", "{}") or "{}")
        except Exception:              # noqa: BLE001
            return {}
        now = time.time()
        return {k: float(v) for k, v in raw.items()
                if isinstance(v, (int, float)) and now - float(v) < HOOK_SEEN_TTL}

    def _save_seen(self) -> None:
        if not self.store:
            return
        try:
            self.store.kv_set("hook_seen", json.dumps(self._seen))
        except Exception:              # noqa: BLE001
            pass

    def seen(self, did: str) -> bool:
        return did in self._seen

    def record(self, did: str) -> None:
        self._seen[did] = time.time()
        if len(self._seen) > 2000:
            for k in sorted(self._seen, key=self._seen.get)[:len(self._seen) - 2000]:
                self._seen.pop(k, None)
        self._save_seen()

    # ---- rate limit ----

    def rate_ok(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        while self._hits and now - self._hits[0] > HOOK_RATE_WINDOW:
            self._hits.popleft()
        if len(self._hits) >= self.rate:
            return False
        self._hits.append(now)
        return True

    # ---- server ----

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._client_cb, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:          # noqa: BLE001
                pass
            self._server = None

    async def _client_cb(self, reader, writer) -> None:
        try:
            status, body = await self._handle(reader)
            await self._send(writer, status, body)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as e:         # noqa: BLE001
            print(f"[hook] error: {type(e).__name__}: {str(e)[:120]}",
                  flush=True)
            try:
                await self._send(writer, 503, b"retry")
            except Exception:          # noqa: BLE001
                pass
        finally:
            try:
                writer.close()
            except Exception:          # noqa: BLE001
                pass

    async def _handle(self, reader) -> tuple:
        method, target, headers, rest = await self._read_head(reader)
        _path = target.split("?", 1)[0].rstrip("/")
        name = ""
        if _path != self.path.rstrip("/"):
            _base = self.path.rstrip("/")
            if self.names and _path.startswith(_base + "/"):
                _cand = _path[len(_base) + 1:]
                if _cand in self.names:
                    name = _cand
            if not name:
                return 404, b"not found"
        elif self.names:
            # A NAMED SERVER HAS NO UNNAMED ROUTE (row 46): /hook on its own
            # would be a delivery with no source, and the name is what says
            # which mapper to use. 404 is the honest answer; the alternative
            # is a turn from "someone".
            return 404, b"not found"
        if method != "POST":
            return 405, b"method not allowed"
        # the cap is checked before reading, and again after: a lying
        # Content-Length must not make us buffer an unbounded body (12-16)
        try:
            declared = int(headers.get("content-length", "0") or 0)
        except ValueError:
            return 400, b"bad content-length"
        if declared < 0 or declared > HOOK_MAX_BODY:
            return 413, b"payload too large"
        body = rest
        if declared > len(body):
            body += await reader.readexactly(declared - len(body))
        body = body[:declared]
        if len(body) > HOOK_MAX_BODY:
            return 413, b"payload too large"
        # auth before the rate limit: a bad signature never spends the
        # budget the real sender needs (Hermes' ordering)
        stamp = headers.get("x-hook-timestamp", "")
        if not signature_ok(body, headers.get("x-hook-signature", ""),
                            self.secret, stamp):
            return 403, b"bad signature"
        # REPLAY GUARD (12-18): the signature above covers the timestamp, so a
        # captured delivery cannot be re-dated, and this bounds it in time.
        # The dedupe below is the second line and not the first: it lives in
        # the store, it is empty after a restart when there is no store, and it
        # holds 2000 entries, so on its own it cannot bound a delivery in time.
        if not timestamp_ok(stamp):
            return 403, b"stale timestamp"
        if not self.rate_ok():
            return 429, b"rate limit exceeded"
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return 400, b"bad json"
        did = delivery_id(body)
        if self.seen(did):
            # 200, not an error: the provider stops retrying a delivery we
            # already committed (12-16)
            return 200, json.dumps({"status": "duplicate",
                                    "delivery_id": did}).encode()
        turn = self._turn(headers, payload)
        if turn is None:
            # an event we do not act on: acked, recorded, and not a turn
            self.record(did)
            return 200, json.dumps({"status": "ignored",
                                    "delivery_id": did}).encode()
        if turn is not None and name:
            turn["hook"] = name
        try:
            await self.on_event(turn)
        except Refused:
            # nothing was committed, so nothing is recorded: the sender must
            # retry this same delivery (12-16)
            return 503, b"retry"
        except Exception as e:         # noqa: BLE001
            print(f"[hook] handler failed: {type(e).__name__}: "
                  f"{str(e)[:120]}", flush=True)
            return 503, b"retry"
        self.record(did)
        return 200, json.dumps({"status": "ok", "delivery_id": did}).encode()

    def _turn(self, headers: dict, payload: dict) -> dict | None:
        """The payload as a turn, when a mapper recognises it; else None.

        With no mappers configured the payload is the turn: a plain hook is
        one source that needs no mapping, and returning None there would make
        every delivery "ignored" (12-16)."""
        if not self.mappers:
            # unchanged behaviour for a plain hook: the body is the event
            return payload if isinstance(payload, dict) else {"payload": payload}
        for header, mapper in self.mappers:
            event = headers.get(str(header).lower(), "")
            if not event:
                continue
            try:
                turn = mapper(event, payload)
            except Exception as e:     # noqa: BLE001
                # a body we cannot render is not a delivery to retry forever:
                # 503 would make the provider redeliver it for days (12-16)
                print(f"[hook] mapper {getattr(mapper, '__name__', '?')} "
                      f"failed on {event}: {type(e).__name__}: "
                      f"{str(e)[:120]}", flush=True)
                return None
            if turn is not None:
                return turn
        return None

    async def _read_head(self, reader) -> tuple:
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await reader.read(4096)
            if not chunk:
                raise ConnectionError("closed")
            head += chunk
            if b"\r\n\r\n" not in head and len(head) > MAX_HEADER:
                raise ConnectionError("headers too large")
        raw, _, rest = head.partition(b"\r\n\r\n")
        lines = raw.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            raise ConnectionError("bad request line")
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return parts[0].upper(), parts[1], headers, rest

    async def _send(self, writer, status: int, data: bytes) -> None:
        head = (f"HTTP/1.1 {status} {REASONS.get(status, 'Error')}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        writer.write(head.encode() + data)
        await writer.drain()


def github_event(event: str, payload: dict) -> dict | None:
    """One GitHub delivery as a turn, or None for events we do not act on.

    A push is the smallest thing that makes the hook real: it names the repo,
    the branch, who pushed and what changed, which is enough for the agent to
    decide whether it matters without asking him first (12-16).

    A second source needs three things and nothing more: a header that says
    which event it is, a function like this one that renders it as text, and
    a route in the server that calls it. Nothing here is GitHub-shaped except
    this function, so adding Linear or a tracker is a second function rather
    than a second framework.
    """
    if str(event or "").lower() != "push":
        return None
    if not isinstance(payload, dict):
        return None
    repo = str(((payload.get("repository") or {}).get("full_name")) or "")
    ref = str(payload.get("ref") or "")
    branch = ref.split("refs/heads/", 1)[1] if "refs/heads/" in ref else ref
    commits = payload.get("commits") or []
    who = str(((payload.get("pusher") or {}).get("name"))
              or ((payload.get("sender") or {}).get("login")) or "someone")
    if not repo or not commits:
        # a branch delete or a force-push with no commits is not a turn
        return None
    lines = [f"{who} pushed {len(commits)} commit"
             f"{'' if len(commits) == 1 else 's'} to {repo} ({branch}):"]
    for c in commits[:5]:
        msg = str(c.get("message") or "").split("\n")[0][:100]
        lines.append(f"- {msg}")
    if len(commits) > 5:
        lines.append(f"- and {len(commits) - 5} more")
    return {"text": "\n".join(lines), "source": "github",
            "event": "push", "repo": repo, "branch": branch,
            "commits": len(commits), "url": str(payload.get("compare") or "")}
