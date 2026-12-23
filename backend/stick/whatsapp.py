"""WhatsApp Cloud API transport: Meta posts in, text and media out.

Why this file. DESIGN.md names WhatsApp as the second channel and the README
named it as the live interface the code did not have. This is a transport, not
a second agent: a verified message becomes an `item` in the same shape the
Telegram poller produces and goes to `agent.handle`, the shared front door.
Burst merge, the claim guard, memory, workers and approvals are the code that
already exists.

What Meta needs from the owner (docs/WHATSAPP.md): a Meta app with the
WhatsApp product, a dedicated phone number, the public webhook URL, and three
values we hold - the phone number id, an access token and the app secret. The
verify token is one he makes up. With the three missing the channel does not
start: `register()` returns None, one line names what is missing (names, never
values), and the agent runs exactly as it did before.

Security:
  * every POST is checked against X-Hub-Signature-256: HMAC-SHA256 over the
    raw body with the app secret. No secret means no channel, so an unsigned
    request can never be accepted.
  * a sender not on the allowlist gets nothing and is logged with the number
    and the time, never the text - the same shape as Telegram's stranger
    line, so a wrong allowlist entry is one log line to find.
  * values never leave the process: logs name fields, never contents.

Replies go to the number of the turn being answered (a contextvar, so two
allowed numbers cannot cross). A background report with no turn behind it
goes to the number that last wrote, which is the single owner.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import os
import tempfile
import re
import time

from dataclasses import dataclass, field

import httpx

from .redact import redact_literals
from .visible import strip_placeholders

# The Graph API base. SOLUS_WA_GRAPH points the client at a stand-in (the
# tests' fake Cloud API); production never sets it.
GRAPH = os.environ.get("SOLUS_WA_GRAPH",
                       "https://graph.facebook.com").rstrip("/")
API_VERSION = os.environ.get("SOLUS_WA_API_VERSION", "v21.0").strip("/")

HOST = "127.0.0.1"
PORT = 8790
PATH = "/webhook"
_MB = 1024 * 1024
# Meta's documented caps per media type, from the Cloud API media reference
# (read 12-16): image 5MB, audio 16MB, video 16MB, document 100MB, animated
# sticker 500KB. They differ, so each is declared rather than one number
# standing for all of them.
DEAD_KEY = "wa_dead_target"      # the shared dead-mark record, one per number
MEDIA_LIMITS = {"image": 5 * _MB, "audio": 16 * _MB, "video": 16 * _MB,
                "document": 100 * _MB, "sticker": 500 * 1024}

OUTBOX_CAP = 20    # messages kept for a later retry
OUTBOX_KEY = "wa_outbox"
OUTBOX_TRIES = 6   # attempts before a message is marked dead, not retried
OUTBOX_BACKOFF = 30.0   # seconds; doubles per attempt
OUTBOX_LATE = 300       # seconds after which a delivered message says it is late
OUTBOX_STALE = 3600     # seconds after which a queued message is not sent at all
OUTBOX_NOTICE_AGE = 24 * 3600   # a notice is kept this long, then dropped
OUTBOX_RETRY_MAX = 600          # the longest gap between attempts
OUTBOX_ABANDON = 7 * 24 * 3600  # a stale row is abandoned only after this

MAX_BODY = 2 * 1024 * 1024        # a webhook bigger than this is refused
MAX_HEADER = 16 * 1024
TEXT_LIMIT = 4000                 # Cloud API body cap is 4096; keep a margin
CAPTION_LIMIT = 1024
SEND_TRIES = 3                    # a failed send is retried, never dropped
SEND_BACKOFF = 1.0                # seconds before the second try, doubled
SEEN_MAX = 1000                   # wamid -> id map kept for redelivery
BUTTON_MAX = 3                    # Cloud API allows three reply buttons
BUTTON_TITLE = 20                 # and their titles are short

# the fields Meta gives us; the first three are the ones that must exist
ENV_KEYS = {
    "phone_number_id": "SOLUS_WA_PHONE_NUMBER_ID",
    "access_token": "SOLUS_WA_ACCESS_TOKEN",
    "app_secret": "SOLUS_WA_APP_SECRET",
    "verify_token": "SOLUS_WA_VERIFY_TOKEN",
}
REQUIRED = ("phone_number_id", "access_token", "app_secret")

# which transport answers: "" is the default one, set per turn by the
# channel that took the message in (the same idea as mirror._APP_ORIGIN)
CHANNEL: contextvars.ContextVar = contextvars.ContextVar(
    "solus_channel", default="")
# the WhatsApp number this turn is answered on
WA_TO: contextvars.ContextVar = contextvars.ContextVar(
    "solus_wa_to", default="")


def digits(number) -> str:
    """A phone number as comparable digits: '+91 90000 00001' and
    '919000000001' are the same person."""
    return re.sub(r"\D+", "", str(number or ""))


def normalize_allowed(values) -> list[str]:
    out: list[str] = []
    for v in values or []:
        d = digits(v)
        if d and d not in out:
            out.append(d)
    return out


def _mime(name: str) -> str:
    import mimetypes
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _graph_err(r) -> str:
    """Meta's own error text and its code, never the request: the token
    rides a header. The code is the part that says whether the failure is
    permanent - 131026 is a number that cannot receive, 130429 is a rate
    limit - so dropping it left every failure looking like every other
    one (12-17)."""
    try:
        obj = r.json()
        err = (obj or {}).get("error") or {}
        msg = str(err.get("message") or obj)
        code = err.get("code")
        return (f"[{code}] {msg}" if code not in (None, "") else msg)[:160]
    except Exception:              # noqa: BLE001
        return str(r.text or "")[:160]


# Permanent: the address itself will never take a message. Meta's code
# first, then the words it carries. Deliberately short - a 131047
# (re-engagement window closed) or a 131051 (unsupported type) is about
# the message or the window, not about a number that has gone away.
DEAD_SIGNS = ("131026", "undeliverable", "not a whatsapp user",
              "no whatsapp account", "not a valid whatsapp number",
              "invalid whatsapp number")
# A rate limit is the platform asking for time, and it is not the same as a
# busy moment: coming back in thirty seconds spends the retry inside the
# window that got us refused, which is what gets an account flagged (12-17).
FLOOD_SIGNS = ("130429", "131056", "rate limit", "too many requests", "429")
FLOOD_FLOOR = 60.0     # never come back sooner than this after a refusal
FLOOD_CAP = 900.0      # and never park the retry past the stale deadline
FLOOD_SLACK = 2.0      # land after the window, not on it


def is_flood_error(error: str) -> bool:
    low = str(error or "").lower()
    return any(sign in low for sign in FLOOD_SIGNS)


# Transient: the platform is busy, the pair is throttled, or the answer
# never came. None of these says anything about the address.
TRANSIENT_SIGNS = ("130429", "131048", "131056", "rate limit", "too many",
                   "429", "500", "502", "503", "504", "service unavailable",
                   "temporarily", "try again", "timeout", "timed out",
                   "connection", "without an ack")


_STATED_WAIT = __import__("re").compile(
    r"(?:retry|flood)[ _-]*(?:after|in|wait)[ :]*([0-9]+(?:\.[0-9]+)?)",
    __import__("re").I)


def stated_wait(error: str) -> float:
    """The window the platform named, or 0.0 when it named none.

    A refusal that says "retry after N" has told us how long to wait; a
    refusal that only says "rate limit" has not (12-17)."""
    m = _STATED_WAIT.search(str(error or ""))
    try:
        return float(m.group(1)) if m else 0.0
    except (TypeError, ValueError):
        return 0.0


def classify_send_error(error: str):
    """'dead', 'transient' or 'unknown' - and only 'dead' marks a target.

    A rate limit is not a dead number and a dead number is not a rate
    limit: the first is the platform asking for time, the second is an
    address that will never take a message. Guessing between them from a
    string that does not say is worse than saying unknown.

    Returns (kind, stated wait) in the same shape as the Telegram door's,
    so one rule serves both (12-17)."""
    low = str(error or "").lower()
    if any(sign in low for sign in DEAD_SIGNS):
        return "dead", 0.0
    if is_flood_error(low):
        return "flood", stated_wait(low)
    if any(sign in low for sign in TRANSIENT_SIGNS):
        return "transient", 0.0
    return "unknown", 0.0


@dataclass
class Credentials:
    phone_number_id: str = ""
    access_token: str = ""
    app_secret: str = ""
    verify_token: str = ""
    allowed: list[str] = field(default_factory=list)

    @property
    def missing(self) -> list[str]:
        return [k for k in REQUIRED if not getattr(self, k)]

    @property
    def ready(self) -> bool:
        return not self.missing


def load_credentials(cfg) -> Credentials:
    """The three secrets and the allowlist, in the order the Telegram token
    already uses: the environment file first (systemd's EnvironmentFile),
    then the app's own secret store - the Messaging page's WhatsApp entry,
    which is write-only and 0600. Never config.yaml, never the repo.

    The allowlist is merged from config.yaml `whatsapp.allowed_numbers`,
    SOLUS_WA_ALLOWED_NUMBERS and the Messaging page, exactly as Telegram's
    ids merge its file and its env var."""
    store = None
    try:
        from .messaging import Messaging
        store = Messaging(cfg.data_dir)
    except Exception:              # noqa: BLE001 - no store means env only
        store = None

    def field(key: str) -> str:
        v = (os.environ.get(ENV_KEYS[key]) or "").strip()
        if v:
            return v
        if store is None:
            return ""
        try:
            return str(store.secret("whatsapp", key) or "").strip()
        except Exception:          # noqa: BLE001 - unreadable is empty
            return ""

    allowed = list(getattr(cfg, "whatsapp_allowed", None) or [])
    for part in (os.environ.get("SOLUS_WA_ALLOWED_NUMBERS") or "").split(","):
        if part.strip():
            allowed.append(part.strip())
    if store is not None:
        try:
            for part in (store.secret("whatsapp", "allowed_numbers")
                         or "").split(","):
                if part.strip():
                    allowed.append(part.strip())
        except Exception:          # noqa: BLE001
            pass
    return Credentials(
        phone_number_id=field("phone_number_id"),
        access_token=field("access_token"),
        app_secret=field("app_secret"),
        verify_token=field("verify_token"),
        allowed=normalize_allowed(allowed))


UNCONFIRMED_WINDOW = 10 * 60.0   # how long a receipt may still resolve one
UNCONFIRMED_QUIET = 180.0        # how long to wait before saying it out loud


class Unconfirmed(Exception):
    """The send left and the server never said it landed: not sent, and not
    known to have failed either.

    It is recorded as unconfirmed with the reason and named for a later
    check, and it is NEVER queued for a retry: a message that did land must
    not be sent twice to a real person. A delivery receipt may resolve it,
    but only when exactly one unconfirmed send fits (12-16)."""


def _may_have_landed(error: str) -> bool:
    """The Telegram door's rule, used unchanged: anything that is not proof
    of a non-delivery may have landed, and a duplicate is worse than a
    delay."""
    from .telegram import may_have_landed
    return may_have_landed(error)


def _wamid(res) -> str:
    """The server's ack for one send, or "" when the response carried none."""
    if not isinstance(res, dict):
        return ""
    msgs = res.get("messages")
    if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict):
        return str(msgs[0].get("id") or "")
    return ""


def signature_ok(body: bytes, header: str, app_secret: str) -> bool:
    """Meta signs the raw request body with the app secret. An empty secret
    never verifies: an unsigned request is not a message from Meta."""
    if not app_secret or not header:
        return False
    want = "sha256=" + hmac.new(app_secret.encode("utf-8"), body or b"",
                                hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, str(header).strip().lower())


def messages_of(payload: dict) -> list[dict]:
    """Every `messages[]` entry in a webhook body, in order. A status
    callback carries none: delivery receipts are not turns."""
    out: list[dict] = []
    for entry in (payload or {}).get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for msg in value.get("messages") or []:
                if isinstance(msg, dict) and msg.get("id"):
                    out.append(msg)
    return out


def _chunks(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    """Split on a line boundary where one is close enough, so a long reply
    is not cut mid-word."""
    text = str(text or "")
    out = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        out.append(text)
    return out


class WhatsApp:
    """One WhatsApp number, one owner: the webhook listener and the client
    that answers on it. The methods mirror the Telegram transport's, so the
    agent never learns which channel it is talking to."""

    def __init__(self, creds: Credentials, store=None, on_message=None,
                 host: str = HOST, port: int = PORT, path: str = PATH):
        self.creds = creds
        self.store = store
        self.on_message = on_message
        self.host = host
        self.port = int(port)
        self.path = path or PATH
        self._client = httpx.AsyncClient(
            # 30s is the budget that decides unconfirmed vs failed. Do not
            # "fix" a slow-but-working API by retrying: a duplicate to a real
            # person is worse than a delay, so the trade is a trickle of
            # in-doubt records instead of two identical messages (12-16)
            timeout=httpx.Timeout(30.0, connect=15.0))
        self._server = None
        self._stopping = False
        # a send that failed after its retries is kept here and goes out
        # with a line saying so as soon as the channel answers. Store-backed:
        # a restart is when an undelivered message is most likely lost.
        self._outbox: list[str] = self._load_outbox()
        # sends that left without an ack: reported, never resent (12-16)
        self.unconfirmed: list = []
        # a restart is the one moment that knows an outage ended, so it is
        # the only thing allowed to abandon a stale row (12-16)
        self._sweep_stale()
        self._flushing = False
        self._tasks: set = set()
        self._seq = 0
        self._seen: dict = {}
        self._last_bad = 0.0
        # the last send error, kept so the outbox can classify the failure
        # instead of guessing from "send failed" (12-17)
        self._last_send_error = ""
        # the obligation row of the send in flight, and the row a failed send
        # hands to the caller that queues or doubts it (main 12-17)
        self._open_obligation = None
        self._last_obligation = None
        self.to = ""                  # the number that last wrote
        self.chat_id = None           # the agent reads it; WA has no chat id
        self.thread_id = None
        self.bot_username = ""
        # what we last sent under each outbound id: WhatsApp has no edit, so
        # a rule that edits a line (a milestone closing, a card resolving)
        # sends the corrected line when the words actually changed
        self._out: dict = {}
        self._out_seq = 0
        if store is not None:
            try:
                self._seq = int(store.kv_get("wa_seq", "0") or 0)
                self._seen = json.loads(store.kv_get("wa_seen", "{}") or "{}")
            except Exception:      # noqa: BLE001 - a bad row is an empty map
                self._seq, self._seen = 0, {}
            if not isinstance(self._seen, dict):
                self._seen = {}

    # ---- identity ----

    @property
    def allowed(self) -> set:
        return set(self.creds.allowed)

    ID_BASE = 2_000_000_000      # above any Telegram id, so the two never
    #                              compare as the same message

    def message_id_for(self, wamid: str) -> int:
        """A stable int per wamid. The front door keys its pending writes,
        its reactions and its "which ask is this" checks on ints (Telegram's
        ids), and Meta retries a webhook for days, so the same wamid must map
        to the same id across restarts. Ids live in their own range: a
        WhatsApp message must never look like the Telegram message with the
        same number, and it must never enter Telegram's dedupe table (whose
        prune would delete Telegram's rows behind it)."""
        if not wamid:
            self._seq = max(self._seq, self.ID_BASE) + 1
            return self._seq
        got = self._seen.get(wamid)
        if got:
            return int(got)
        self._seq = max(self._seq, self.ID_BASE) + 1
        self._seen[wamid] = self._seq
        if len(self._seen) > SEEN_MAX:
            for k in list(self._seen)[:len(self._seen) - SEEN_MAX]:
                self._seen.pop(k, None)
        if self.store is not None:
            try:
                self.store.kv_set("wa_seq", str(self._seq))
                self.store.kv_set("wa_seen", json.dumps(self._seen))
            except Exception:      # noqa: BLE001 - dedupe is best effort
                pass
        return self._seq

    # ---- logging (numbers and times, never contents) ----

    def _note_stranger(self, number: str) -> None:
        when = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime())
        print(f"[whatsapp] stranger message from={number or 'unknown'} "
              f"at={when} (not on the allowlist: ignored)", flush=True)

    def _note_unsupported(self, kind: str, number: str) -> None:
        when = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime())
        print(f"[whatsapp] unsupported message type={kind or 'unknown'} "
              f"from={number or 'unknown'} at={when} (ignored)", flush=True)

    def _note_bad_signature(self, peer: str) -> None:
        """One line a minute at most: a probe should not become a log flood."""
        now = time.time()
        if now - self._last_bad < 60:
            return
        self._last_bad = now
        when = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(now))
        print(f"[whatsapp] unsigned or badly signed POST from={peer} "
              f"at={when} (refused)", flush=True)

    def _note_webhook(self) -> None:
        """A health check reads this from the store: proof Meta is reaching
        the webhook, at most one write every 20s."""
        if self.store is None:
            return
        now = time.time()
        if now - getattr(self, "_webhook_note", 0.0) < 20:
            return
        self._webhook_note = now
        try:
            self.store.kv_set("wa_last_webhook", f"{now:.3f}")
        except Exception:              # noqa: BLE001 - health is never the job
            pass

    # ---- inbound ----

    def inbound(self, payload: dict) -> list[dict]:
        """The webhook body as front-door items. Strangers are dropped here,
        before anything is stored or answered."""
        out: list[dict] = []
        # delivery receipts were being thrown away, which is why an
        # unconfirmed send could never resolve (12-16)
        self._read_statuses(payload)
        for msg in messages_of(payload):
            number = digits(msg.get("from"))
            if number not in self.allowed:
                self._note_stranger(number)
                continue
            item = self.item_for(msg, number)
            if item is not None:
                out.append(item)
        return out

    def _read_statuses(self, payload: dict) -> None:
        """Resolve what we could not confirm, when the receipt is unambiguous.

        A withheld ack means we never got a wamid, so a receipt is matched on
        recipient plus a bounded window - and only when exactly one
        unconfirmed send fits. Two candidates stay unconfirmed: picking the
        most recent of several is a guess dressed as a fact, and telling him a
        message arrived when a different one did is worse than saying we do
        not know (12-16)."""
        try:
            entries = payload.get("entry") or []
        except AttributeError:
            return
        for entry in entries:
            for change in (entry.get("changes") or []):
                value = change.get("value") or {}
                for st in (value.get("statuses") or []):
                    if str(st.get("status") or "") not in ("delivered", "read"):
                        continue
                    self._resolve_one(digits(st.get("recipient_id")),
                                      str(st.get("id") or ""))

    def _resolve_one(self, number: str, wamid: str) -> bool:
        now = time.time()
        cands = [u for u in self.unconfirmed
                 if u.get("id") and now - float(u.get("ts") or 0)
                 <= UNCONFIRMED_WINDOW]
        if len(cands) != 1:
            print(f"[whatsapp] receipt for {wamid or '?'} left unconfirmed: "
                  f"{len(cands)} candidate(s)", flush=True)
            return False
        rec = cands[0]
        try:
            self.store.delivery_sent(rec["id"])
        except Exception:              # noqa: BLE001
            pass
        self.unconfirmed.remove(rec)
        print(f"[whatsapp] unconfirmed resolved as delivered: "
              f"{rec['text']!r}", flush=True)
        return True

    def item_for(self, msg: dict, number: str) -> dict | None:
        """One Cloud API message in the shape `agent.handle` already takes
        (the same keys the Telegram poller sets)."""
        kind = str(msg.get("type") or "")
        wamid = str(msg.get("id") or "")
        # the wamid is the identity, and a redelivery is assumed to carry the
        # same content under it: a seen id is dropped whatever its body says
        # (12-16). Meta only ever redelivers the identical body, so this
        # assumes what it actually sends rather than a case that cannot occur.
        fresh = bool(wamid) and wamid not in self._seen
        item = {"text": "", "message_id": self.message_id_for(wamid),
                "source": "whatsapp", "wa_id": number,
                "wa_message_id": wamid, "_fresh": fresh or not wamid}
        if kind == "text":
            item["text"] = str((msg.get("text") or {}).get("body")
                               or "").strip()
            return item
        if kind in ("image", "sticker"):
            from . import vision
            media = msg.get(kind) or {}
            item["photo_file_id"] = "wa:" + str(media.get("id") or "")
            item["text"] = str(media.get("caption") or "").strip() or (
                vision.BARE_PHOTO_ASK if kind == "image"
                else "What is in this sticker?")
            return item
        if kind in ("voice", "audio"):
            media = msg.get(kind) or {}
            item["voice_file_id"] = "wa:" + str(media.get("id") or "")
            item["voice_duration"] = int(media.get("duration") or 0)
            item["voice_mime"] = media.get("mime_type") or "audio/ogg"
            return item
        if kind == "document":
            doc = msg.get("document") or {}
            item["document_file_id"] = "wa:" + str(doc.get("id") or "")
            item["document_name"] = doc.get("filename") or "file"
            item["text"] = str(doc.get("caption") or "").strip()
            return item
        if kind == "button":
            b = msg.get("button") or {}
            item["text"] = str(b.get("text") or "").strip()
            if b.get("payload"):
                # a tapped reply button is the owner answering a card: the
                # same callback path a Telegram button tap takes
                item["callback_id"] = str(b["payload"])
                item["data"] = str(b["payload"])
            return item
        if kind == "interactive":
            inter = msg.get("interactive") or {}
            br = inter.get("button_reply") or inter.get("list_reply") or {}
            if not br.get("id"):
                self._note_unsupported("interactive", number)
                return None
            item["callback_id"] = str(br["id"])
            item["data"] = str(br["id"])
            item["text"] = str(br.get("title") or "").strip()
            return item
        if kind == "reaction":
            return None               # a tapback is not a turn
        self._note_unsupported(kind, number)
        return None

    async def _dispatch(self, item: dict) -> None:
        """One turn, on the channel that took it in. The contextvar is set
        inside the task, so overlapping turns never share a recipient."""
        self.to = item.get("wa_id") or self.to
        token = CHANNEL.set("whatsapp")
        to_token = WA_TO.set(item.get("wa_id") or "")
        try:
            if not item.pop("_fresh", True):
                print("[whatsapp] duplicate delivery dropped", flush=True)
                return
            await self.on_message(item)
        except Exception as e:         # noqa: BLE001 - one turn never kills
            print(f"[whatsapp] turn failed: {type(e).__name__}: "
                  f"{str(e)[:160]}", flush=True)
        finally:
            WA_TO.reset(to_token)
            CHANNEL.reset(token)

    # ---- the webhook ----

    async def start(self) -> None:
        self._stopping = False
        # anything a failed send kept before the last restart goes out now
        try:
            await self._flush_outbox()
        except Exception:          # noqa: BLE001 - boot never fails on this
            pass
        self._server = await asyncio.start_server(
            self._client_cb, self.host, self.port)
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]

    async def serve(self) -> None:
        if self._server is None:
            await self.start()
        try:
            while not self._stopping:
                await asyncio.sleep(0.5)
        finally:
            await self.stop()

    async def serve_guarded(self, app=None) -> None:
        """An enabled channel that cannot start says so once and leaves the
        turn path alone, like the key gateway."""
        try:
            await self.start()
        except Exception as e:         # noqa: BLE001
            print(f"[whatsapp] webhook did not start on {self.host}:"
                  f"{self.port}: {type(e).__name__}: {str(e)[:160]}",
                  flush=True)
            return
        print(f"[whatsapp] webhook listening on http://{self.host}:"
              f"{self.port}{self.path}", flush=True)
        await self.serve()

    async def stop(self) -> None:
        self._stopping = True
        if self._server is not None:
            self._server.close()
            self._server = None
        for t in list(self._tasks):
            t.cancel()
        self._tasks.clear()

    async def close(self) -> None:
        await self.stop()
        await self._client.aclose()

    async def _client_cb(self, reader, writer) -> None:
        peer = (writer.get_extra_info("peername") or ("?",))[0]
        try:
            try:
                method, target, headers, body = await asyncio.wait_for(
                    self._read_request(reader), 30)
            except asyncio.TimeoutError:
                return await self._send(writer, 408, "text/plain", b"timeout")
            path = target.split("?", 1)[0]
            if path.rstrip("/") != self.path.rstrip("/"):
                return await self._send(writer, 404, "text/plain",
                                        b"not found")
            if method == "GET":
                return await self._handshake(target, writer)
            if method != "POST":
                return await self._send(writer, 405, "text/plain",
                                        b"method not allowed")
            if not signature_ok(body, headers.get("x-hub-signature-256", ""),
                                self.creds.app_secret):
                self._note_bad_signature(peer)
                return await self._send(writer, 403, "text/plain",
                                        b"bad signature")
            try:
                payload = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return await self._send(writer, 400, "text/plain", b"bad json")
            # ack first: Meta gives the webhook five seconds and a turn can
            # take minutes
            await self._send(writer, 200, "text/plain", b"EVENT_RECEIVED")
            self._note_webhook()
            for item in self.inbound(payload):
                t = asyncio.create_task(self._dispatch(item))
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as e:         # noqa: BLE001
            print(f"[whatsapp] webhook error: {type(e).__name__}: "
                  f"{str(e)[:160]}", flush=True)
        finally:
            try:
                writer.close()
            except Exception:          # noqa: BLE001
                pass

    async def _handshake(self, target: str, writer) -> None:
        """Meta's subscription check: echo hub.challenge when the verify
        token matches, refuse otherwise."""
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(target).query)
        mode = (q.get("hub.mode") or [""])[0]
        token = (q.get("hub.verify_token") or [""])[0]
        challenge = (q.get("hub.challenge") or [""])[0]
        if mode != "subscribe":
            return await self._send(writer, 400, "text/plain", b"bad mode")
        if not self.creds.verify_token or not hmac.compare_digest(
                token, self.creds.verify_token):
            print("[whatsapp] handshake refused: verify token does not match",
                  flush=True)
            return await self._send(writer, 403, "text/plain", b"bad token")
        await self._send(writer, 200, "text/plain",
                         challenge.encode() or b"ok")

    async def _read_request(self, reader):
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
        try:
            n = int(headers.get("content-length", "0") or 0)
        except ValueError:
            raise ConnectionError("bad content-length")
        if n < 0 or n > MAX_BODY:
            raise ConnectionError("body too large")
        while len(rest) < n:
            chunk = await reader.read(min(65536, n - len(rest)))
            if not chunk:
                raise ConnectionError("closed")
            rest += chunk
        return parts[0].upper(), parts[1], headers, rest[:n]

    async def _send(self, writer, status: int, ctype: str, data: bytes) -> None:
        reasons = {200: "OK", 400: "Bad Request", 403: "Forbidden",
                   404: "Not Found", 405: "Method Not Allowed",
                   408: "Request Timeout"}
        head = (f"HTTP/1.1 {status} {reasons.get(status, 'Error')}\r\n"
                f"Content-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
                f"Connection: close\r\n\r\n")
        writer.write(head.encode() + data)
        await writer.drain()

    # ---- outbound ----

    def _base(self) -> str:
        return f"{GRAPH}/{API_VERSION}"

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.creds.access_token}"}

    # the biggest file this door takes in one message: the document cap,
    # which is what `_file_limit` on the agent reads. Media that has its own
    # cap asks `file_limit_for`.
    file_limit = MEDIA_LIMITS["document"]

    def file_limit_for(self, kind: str) -> int:
        return MEDIA_LIMITS.get(str(kind or ""), self.file_limit)

    def _recipient(self) -> str:
        return WA_TO.get() or self.to

    #: what a redelivery says when the attempt before it may have landed
    DUP_MARK = "(sent again - this may be a repeat)"

    def _obligation_open(self, kind: str, summary: str) -> int | None:
        """The pending row for a send that is about to happen, or None.

        THE ROW EXISTS BEFORE THE SEND (main 12-17). Every other row on this
        channel was written after a failure, so a crash between "the answer
        is ready" and the server's ack left nothing at all: the words gone
        and nothing saying so. Best-effort like the rest of the ledger - if it
        cannot be written the send still goes."""
        if not self.store:
            return None
        if getattr(self, "_last_obligation", None):
            # the same send, trying again: one row for one send
            self._open_obligation = self._last_obligation
            return self._last_obligation
        try:
            did = self.store.delivery_add(
                "whatsapp", str(kind or "text"),
                (str(summary or "").strip().split("\n")[0][:120]
                 or "(" + str(kind) + ")"))
            self._open_obligation = did
            return did
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[whatsapp] obligation row not written: {e}", flush=True)
            self._open_obligation = None
            return None

    def _obligation_settled(self, did) -> None:
        """The send landed: the row says so, and no caller needs it."""
        self._open_obligation = None
        self._last_obligation = None
        if not did or not self.store:
            return
        try:
            self.store.delivery_sent(did)
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[whatsapp] obligation row not settled: {e}", flush=True)

    def _obligation_failed(self, did, error: str = "") -> None:
        """The send did not go: the row stays for the caller that queues or
        doubts it, and it carries the kind of failure and the wait the
        platform asked for, so a restart can tell what happened."""
        if not did:
            return
        self._last_obligation = did
        if not self.store:
            return
        try:
            kind, wait = classify_send_error(str(error or ""))
            self.store.delivery_attempt(did, str(error or "")[:300], None,
                                        kind=kind, wait=wait)
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[whatsapp] obligation kind not written: {e}", flush=True)

    def _take_obligation(self) -> int | None:
        """The pending row of the send that just failed, once."""
        did = getattr(self, "_last_obligation", None)
        self._last_obligation = None
        self._open_obligation = None
        return did

    def _doubt_on_row(self, did, error: str = "", attempt: int = 0) -> None:
        """The row says WHICH attempt may have landed, and what it said.

        A flag could not tell a timeout at the second attempt from a 500 at
        the first; these two can (main 12-17)."""
        if not did or not self.store:
            return
        try:
            self.store.delivery_dup_risk(did, str(error or "")[:300],
                                         attempt=attempt)
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[whatsapp] duplicate mark not written: {e}", flush=True)

    async def _retry(self, what: str, fn, on_doubt=None):
        """A send that fails is retried with backoff, never dropped: the
        words were already produced and he is waiting for them.

        A target already known dead gets one attempt, not the budget: the
        mark is only worth having if the send asks (12-17)."""
        tries = 1 if (what == "send" and self.target_dead()) else SEND_TRIES
        delay = SEND_BACKOFF
        for attempt in range(1, tries + 1):
            try:
                return await fn()
            except Exception as e:     # noqa: BLE001
                self._last_send_error = f"{type(e).__name__}: {e}"
                if attempt == tries:
                    print(f"[whatsapp] {what} failed after {tries} "
                          f"tries: {type(e).__name__}: {str(e)[:160]}",
                          flush=True)
                    if "timeout" in type(e).__name__.lower() \
                            or "timeout" in str(e).lower():
                        # it may have landed and the answer never came:
                        # unconfirmed, not "did not go" (12-16)
                        raise Unconfirmed(f"{type(e).__name__}: {e}")
                    return None
                if on_doubt is not None and _may_have_landed(
                        self._last_send_error):
                    # A REDELIVERY THAT MIGHT DUPLICATE CARRIES THE MARK
                    # (main 12-17). An attempt that provably did not leave is
                    # retried clean; one that may have landed is only ever
                    # repeated with the mark on it, and the row says the same.
                    try:
                        on_doubt(self._last_send_error, attempt)
                    except Exception:      # noqa: BLE001 - never block a send
                        pass
                await asyncio.sleep(delay)
                delay *= 2
        return None

    async def _post(self, payload: dict) -> dict:
        url = f"{self._base()}/{self.creds.phone_number_id}/messages"
        r = await self._client.post(url, json=payload, headers=self._auth())
        if r.status_code >= 400:
            raise RuntimeError(f"graph {r.status_code}: {_graph_err(r)}")
        body = r.json()
        # an error body is a failure at any status: a 200 carrying an error
        # was being recorded as delivered, which is a success check that
        # never looked (12-16)
        if isinstance(body, dict) and body.get("error"):
            raise RuntimeError(f"graph 200: {_graph_err(r)}")
        return body

    async def _report_unconfirmed(self) -> None:
        """Say the one sentence, on the next turn to him, and once.

        Not a timer: a timer during an outage tries to tell him over the same
        dead channel and produces a second silent failure instead of a
        notice. If he never writes again the sentence never comes, and a send
        he never noticed is not worth a notice (12-16)."""
        now = time.time()
        due = [u for u in self.unconfirmed
               if not u.get("told")
               and now - float(u.get("ts") or 0) >= UNCONFIRMED_QUIET]
        if not due:
            return
        line = ("I sent you something a few minutes ago and never got word "
                "that it arrived. If it didn't show up, tell me and I'll "
                "send it again.")
        sent = await self._send_text(line)
        if sent is None:
            return               # said when the channel is really back
        for u in due:
            u["told"] = True

    async def send(self, text, reply_to=None, buttons=None) -> int | None:
        """One reply, as text or as up to three reply buttons."""
        text = strip_placeholders(str(text or "").replace("\x00", ""))
        # before anything else on this turn: if a send is still in doubt and
        # old enough to matter, he hears it now (12-16)
        try:
            await self._report_unconfirmed()
        except Exception:              # noqa: BLE001 - never block a reply
            pass
        if buttons:
            # A CARD HAS A ROW BEFORE IT IS SENT, LIKE ANY OTHER MESSAGE
            # (main 12-17): it had none, so a crash between "the card is
            # ready" and the ack left nothing, and a refused card was dropped
            # with no row, no queue and nothing said.
            did = self._obligation_open("text", text)
            try:
                mid = await self._send_buttons(text, buttons)
            except Unconfirmed as e:
                self._obligation_failed(did, str(e))
                self._note_unconfirmed(text, str(e))
                return None
            if mid is None:
                self._obligation_failed(did, self._last_send_error)
                if str(text or "").strip():
                    self._queue(str(text))      # adopts that row
                print(f"[whatsapp] kept the card for a later retry: "
                      f"{len(str(text or ''))} chars", flush=True)
                return None
            self._obligation_settled(did)
            return mid
        from .telegram import outgoing_text
        # the same words Telegram gets, in this channel's own markup: **bold**
        # becomes *bold*, a heading loses its hashes, a link keeps its label
        from .msgshape import for_whatsapp
        unconfirmed = False
        try:
            mid = await self._send_text(
                for_whatsapp(redact_literals(outgoing_text(text))))
        except Unconfirmed as e:
            # it left and nothing said it landed. NOT queued for retry: a
            # message that did land must never be sent twice to a real
            # person, so this is reported with the reason and left for a
            # later check to decide (12-16)
            self._note_unconfirmed(text, str(e))
            unconfirmed = True
            mid = None
        if mid is None and not unconfirmed:
            if classify_send_error(self._last_send_error)[0] == "dead":
                # a number that cannot receive: queueing it would be a
                # message that can never arrive, counted as pending. Say it
                # once and record it dead with the reason (12-17)
                self._note_dead_target(self._last_send_error)
                item = {"kind": "text", "text": str(text),
                        "queued_at": time.time()}
                self._queue(item)
                self._outbox.remove(item)
                self._save_outbox()
                await self._mark_dead(
                    item, why=f"dead target: {self._last_send_error}"[:200])
                return None
            if str(text or "").strip():
                self._queue(str(text))
            print(f"[whatsapp] kept for a later retry: {len(text)} chars",
                  flush=True)
        else:
            await self._flush_outbox()
        return mid

    def undelivered(self) -> int:
        """How many messages are waiting to be sent again."""
        return len(self._outbox)

    def _sweep_stale(self) -> None:
        """Abandon the stale rows that are never coming back: recoverable is
        not permanent, and only a boot knows how long the channel was gone
        (12-16)."""
        if not self.store:
            return
        cutoff = time.time() - OUTBOX_ABANDON
        try:
            rows = self.store.delivery_rows("stale", limit=500)
        except Exception:          # noqa: BLE001 - never block a boot
            return
        for r in rows:
            try:
                if float(r.get("ts") or 0) < cutoff:
                    self.store.delivery_dead(
                        r["id"], "abandoned at boot: stale past "
                                 f"{int(OUTBOX_ABANDON // 86400)} days")
            except Exception:      # noqa: BLE001
                pass

    def _gap_ids(self) -> list:
        if not self.store:
            return []
        try:
            return [int(x) for x in json.loads(
                self._store.kv_get("wa_gap", "[]") or "[]")]
        except Exception:          # noqa: BLE001
            return []

    async def _announce_gap(self) -> bool:
        """One line on recovery, not one per message.

        After an outage he needs to know there is a gap and how big it is:
        silence is what makes him stop trusting the box, and a per-message
        notice cannot survive the outage that caused it (12-16)."""
        if not self.store:
            return True
        try:
            rows = self.store.delivery_rows("stale", limit=200)
        except Exception:          # noqa: BLE001
            return True
        said = self._gap_ids()
        fresh = [r for r in rows if r["id"] not in said]
        if not fresh:
            return True
        heads = [str(r.get("summary") or "(a file)").split("\n")[0][:40]
                 for r in fresh[:3]]
        line = (f"While the channel was down, {len(fresh)} answer(s) went "
                "stale and were not sent: " + "; ".join(heads)
                + ". Ask me again and I'll do them fresh.")
        res = await self._send_text(line)
        if res is None:
            return False           # said when the channel is really back
        try:
            self.store.kv_set("wa_gap", json.dumps(
                said + [r["id"] for r in fresh]))
        except Exception:          # noqa: BLE001
            pass
        return True

    def _load_outbox(self) -> list:
        if not self.store:
            return []
        try:
            items = json.loads(self.store.kv_get(OUTBOX_KEY) or "[]")
        except Exception:          # noqa: BLE001 - a bad blob is not a crash
            return []
        out = []
        for it in items:
            if isinstance(it, str):
                if it.strip():
                    out.append({"kind": "text", "text": it})
            elif isinstance(it, dict) and it.get("kind"):
                out.append(it)
        return out[-OUTBOX_CAP:]

    def _save_outbox(self) -> None:
        if not self.store:
            return
        try:
            self.store.kv_set(OUTBOX_KEY, json.dumps(self._outbox))
        except Exception:          # noqa: BLE001 - never lose a reply to this
            pass

    def _queue(self, item) -> None:
        """Keep one message or file for a later retry, bounded so a wedged
        send cannot grow the queue without end."""
        if isinstance(item, str):
            item = {"kind": "text", "text": item}
        item.setdefault("attempts", 0)
        item.setdefault("next_at", 0.0)
        item.setdefault("queued_at", time.time())
        if self.store and not item.get("id"):
            _open = self._take_obligation()
            if _open:
                item["id"] = _open
        if self.store and not item.get("id"):
            try:
                summary = (str(item.get("text") or "")
                           or str(item.get("name") or "")
                           or os.path.basename(str(item.get("path") or "")))
                item["id"] = self.store.delivery_add(
                    "whatsapp", item.get("kind", "text"),
                    summary.strip().split("\n")[0][:120] or "(file)")
            except Exception:      # noqa: BLE001 - the ledger never blocks
                pass
        self._outbox.append(item)
        if len(self._outbox) > OUTBOX_CAP:
            dropped = len(self._outbox) - OUTBOX_CAP
            self._outbox = self._outbox[dropped:]
            print(f"[whatsapp] outbox full: dropped {dropped} oldest",
                  flush=True)
        self._save_outbox()

    @staticmethod
    def _forget_temp(path: str) -> None:
        """A queued file is deleted once it has gone through, and only
        then: while it is queued it is the only copy (12-16)."""
        try:
            root = os.path.realpath(tempfile.gettempdir())
            real = os.path.realpath(str(path))
            if real.startswith(root + os.sep) and os.path.isfile(real):
                os.unlink(real)
        except OSError:
            pass

    async def _flush_outbox(self, force: bool = False) -> None:
        """Send what a failed attempt kept, with one line that says so.

        The same rule as the Telegram door: backoff per attempt, and a
        message marked dead after the last attempt rather than retried
        forever (12-16)."""
        if self._flushing:
            return
        if self.target_dead():
            # an automatic flush never retries a marked target; what is
            # queued is recorded as dead with the reason, because it will
            # never go out and a pending row would be a lie (12-17)
            for item in list(self._outbox):
                if item.get("notice"):
                    continue
                self._outbox.remove(item)
                await self._mark_dead(
                    item, why="dead target: the number will not accept a "
                              "message")
            self._save_outbox()
            return
        # said once when the channel is back, even with an empty outbox: a
        # gap is exactly when there is nothing left to send (12-16)
        if time.time() - getattr(self, "_gap_checked", 0.0) > 60:
            if await self._announce_gap():
                self._gap_checked = time.time()
        if not self._outbox:
            return
        self._flushing = True
        try:
            now = time.time()
            # what is too old goes first, over the whole outbox and not only
            # the items due now: a backoff that lands past the deadline must
            # not keep a dead-on-arrival message alive (12-16)
            for item in list(self._outbox):
                age = self._age_of(item)
                if (age is not None and age >= OUTBOX_STALE
                        and not item.get("notice")):
                    self._outbox.remove(item)
                    self._save_outbox()
                    await self._mark_dead(item, why="too old", age=age,
                                          recoverable=True)
            due = [it for it in self._outbox
                   if force or float(it.get("next_at") or 0) <= now]
            if not due:
                return
            # THE LEAD-IN IS NOT A SEND OF ITS OWN (12-18). Same defect as the
            # Telegram flush, and worse here: it had no once-only flag, so a
            # channel that kept refusing posted "One message didn't get through
            # earlier. Here it is:" on every pass with nothing behind it. It
            # now rides in the first due message's own send.
            if not all(it.get("notice") for it in due):
                due[0]["_lead_in"] = True
            for item in list(due):
                if item not in self._outbox:
                    continue
                mine = self._age_of(item)
                if (not item.get("notice")
                        and (mine is None or mine > OUTBOX_LATE)):
                    # the late note rides with the message it introduces, for
                    # the same reason: on its own it promises a message the
                    # next pass may drop as too old
                    item["_late_note"] = self._late_line(mine)
                ok = await self._deliver_item(item)
                if ok:
                    self._outbox.remove(item)
                    self._save_outbox()
                    self._settle_sent(item)
                    continue
                await self._after_failure(
                    item, self._last_send_error or "send failed")
                return                  # one failure stops the pass
        finally:
            self._flushing = False

    @staticmethod
    def _age_of(item: dict):
        """How old a queued item is, measured from when it was queued.

        Never from a timestamp the work carried: a job that ran for ninety
        minutes produces a result that is new the moment it is queued, and
        measuring from the work's own clock would drop his answer as too old
        the second it existed (12-16). None means the age is unknown - an
        item saved by a build before queued_at existed - and an unknown age
        is said out loud, never guessed into a drop.
        """
        q = item.get("queued_at")
        if q is None:
            return None
        return time.time() - float(q)

    async def _deliver_item(self, item: dict) -> bool:
        from .msgshape import for_whatsapp
        from .telegram import outgoing_text
        if item.get("kind") == "voice":
            path = str(item.get("path") or "")
            try:
                with open(path, "rb") as f:
                    audio = f.read()
            except OSError:
                return False
            mid = await self._upload(audio, "audio/ogg",
                                     os.path.basename(path) or "voice.ogg")
            if not mid:
                return False
            got = await self._send_media("audio", {"id": mid})
            if got:
                self._forget_temp(path)
            return bool(got)
        if item.get("kind") == "photo":
            path = str(item.get("path") or "")
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                return False
            name = os.path.basename(path)
            mid = await self._upload(data, _mime(name), name)
            if not mid:
                return False
            got = await self._send_media("image", {"id": mid},
                                         str(item.get("caption") or ""))
            return bool(got)
        if item.get("kind") == "doc":
            ok = await self._send_document_once(
                item.get("path", ""), item.get("caption", ""),
                item.get("name") or os.path.basename(
                    str(item.get("path", ""))))
            if ok:
                self._forget_temp(item.get("path", ""))
            return ok
        # THE ITEM'S OWN ROW IS THE ROW (main 12-17): opening another here
        # left a second row for one thing he was told
        _body = for_whatsapp(
            redact_literals(outgoing_text(item.get("text", ""))))
        _late = item.get("_late_note")
        if _late:
            _body = _late + "\n" + _body
        if item.get("_lead_in"):
            _body = ("One message didn't get through earlier. Here it is:\n"
                     + _body)
        mid = await self._send_text(_body, obligation=False)
        return mid is not None

    @staticmethod
    def _late_line(age) -> str:
        if age is None:
            when = "earlier"
        else:
            mins = int(age // 60)
            when = (f"{mins} minutes" if mins < 90
                    else f"{round(mins / 60)} hours")
        return f"This was ready {when} ago, so it may be out of date."

    async def _say_late(self, age: float) -> None:
        """The note on its own; the flush rides it in the message instead."""
        await self._send_text(self._late_line(age))

    async def _after_failure(self, item: dict, error: str) -> None:
        kind, wait = classify_send_error(error)
        item["attempts"] = int(item.get("attempts") or 0) + 1
        if kind == "dead" and not item.get("notice"):
            # the number will never take it: say so once, stop trying, and
            # mark the target so the next message does not spend six
            # attempts learning the same thing (12-17)
            if item in self._outbox:
                self._outbox.remove(item)
            self._save_outbox()
            self._note_dead_target(error)
            await self._mark_dead(item, why=f"dead target: {error}"[:200])
            return
        if kind == "flood" and wait >= OUTBOX_STALE:
            # the platform refused us for longer than we hold a message: say
            # so now rather than park it and drop it silently later
            if item in self._outbox:
                self._outbox.remove(item)
            self._save_outbox()
            await self._mark_dead(
                item, why=f"refused for {int(wait)}s: longer than we hold "
                          "a message")
            return
        if kind == "flood" and wait > 0:
            # a stated window is the floor: never come back before it, and
            # never later than our own deadline
            delay = min(max(wait, FLOOD_FLOOR), FLOOD_CAP) + FLOOD_SLACK
        elif kind == "flood":
            # no window named: the floor, growing, capped
            delay = min(max(FLOOD_FLOOR,
                            OUTBOX_BACKOFF * (2 ** (item["attempts"] - 1))),
                        FLOOD_CAP) + FLOOD_SLACK
        else:
            delay = min(OUTBOX_BACKOFF * (2 ** (item["attempts"] - 1)),
                        OUTBOX_RETRY_MAX)
        item["next_at"] = time.time() + delay
        self._save_outbox()
        did = item.get("id")
        if self.store and did:
            try:
                self.store.delivery_attempt(did, error, item["next_at"])
            except Exception:      # noqa: BLE001
                pass
        if not item.get("notice"):
            age = self._age_of(item)
            if age is not None and age >= OUTBOX_STALE:
                # the deadline is an age, not a count of attempts, and it
                # holds on every path, including a failed lead-in (12-16)
                if item in self._outbox:
                    self._outbox.remove(item)
                self._save_outbox()
                await self._mark_dead(item, why="too old", age=age,
                                      recoverable=True)
                return
        if item.get("notice"):
            age = self._age_of(item)
            if age is not None and age > OUTBOX_NOTICE_AGE:
                if item in self._outbox:
                    self._outbox.remove(item)
                self._save_outbox()
            return
        # a count is not an age: the message keeps trying until it is too
        # old to be worth sending (12-16)

    def _settle_sent(self, item: dict) -> None:
        self._clear_dead_target()
        did = item.get("id")
        if self.store and did:
            try:
                self.store.delivery_sent(did)
            except Exception:      # noqa: BLE001
                pass

    def _note_dead_target(self, why: str = "") -> None:
        """The number will never take a message: one record, the same one the
        Telegram door uses (stick/deadmark.py).

        This was a copy - its own key, no reason, rewritten on every failure -
        which is how two copies of one rule drift apart. Written once per
        address, with the reason, so the line he reads says what happened and
        "since" means since."""
        from . import deadmark as _dm
        _dm.mark(self.store, DEAD_KEY, self._recipient(), why)

    def dead_target_info(self) -> dict:
        from . import deadmark as _dm
        return _dm.info(self.store, DEAD_KEY, self._recipient())

    def target_dead(self) -> bool:
        return bool(self.dead_target_info())

    def _clear_dead_target(self) -> None:
        from . import deadmark as _dm
        _dm.clear(self.store, DEAD_KEY, self._recipient())

    async def _mark_dead(self, item: dict, why: str = "gave up after retries",
                         age: float = 0.0,
                         recoverable: bool = False) -> None:
        """A message that never went through is said once, then left. The
        line is queued when it cannot go out now, and a notice that dies is
        never announced again (12-16)."""
        did = item.get("id")
        if self.store and did:
            try:
                if recoverable:
                    self.store.delivery_stale(did, why)
                else:
                    self.store.delivery_dead(did, why)
            except Exception:      # noqa: BLE001
                pass
        if item.get("notice"):
            return
        if self.target_dead():
            # nothing can be said to a number that does not accept messages
            return
        if recoverable:
            # no per-message line: the notice would be another send on the
            # same dead channel, and in a long outage it dies too, which is
            # how a three-hour gap ended with nothing said at all (12-16).
            # The recovery line counts these instead.
            return
        summary = (str(item.get("text") or "")
                   or str(item.get("name") or "a file")).strip()
        summary = summary.split("\n")[0][:80]
        if why.startswith("refused for"):
            # the platform named a window longer than we hold a message: say
            # that, rather than the generic "couldn't deliver" (12-17)
            line = ("The platform refused that message for longer than I "
                    "hold one, so it is not going out. Ask me again and "
                    "I'll send it fresh.")
        elif why == "too old":
            mins = int(age // 60)
            when = (f"{mins} minutes" if mins < 90
                    else f"{round(mins / 60)} hours")
            line = (f"That answer is {when} old now, so I am not sending it: "
                    "it would read as current when it is not. Ask me again "
                    "and I'll do it fresh.")
        else:
            line = (f"I couldn't deliver this: {summary}. It is in the "
                    "delivery log, so nothing is lost.")
        mid = await self._send_text(line)
        if mid is None:
            self._queue({"kind": "text", "text": line, "notice": True})

    def deliveries(self, state: str | None = None, limit: int = 20) -> list:
        """The ledger he can open: what was sent, pending, or failed."""
        if not self.store:
            return []
        try:
            return self.store.delivery_rows(state, limit)
        except Exception:          # noqa: BLE001
            return []

    def _note_unconfirmed(self, text: str, why: str) -> None:
        """Report a send that is in doubt, naming it, and never resend it
        automatically: "I cannot tell whether it went" is its own outcome
        (12-16)."""
        first = str(text or "").strip().split("\n")[0][:60]
        did = self._take_obligation()
        if self.store:
            try:
                if not did:
                    did = self.store.delivery_add("whatsapp", "text", first)
                self.store.delivery_unconfirmed(did, why)
            except Exception:          # noqa: BLE001
                did = None
        self.unconfirmed.append({"text": first, "why": why,
                                 "id": did, "ts": time.time()})
        print(f"[whatsapp] unconfirmed, not resent: {first!r} ({why})",
              flush=True)

    async def _send_text(self, text: str, obligation: bool = True) -> int | None:
        to = self._recipient()
        if not to or not text:
            return None
        if not any(c.isalnum() or c == "?" for c in text):
            return None               # emoji-only text is never a reply
        from .msgshape import split as _shape_split
        # THE ROW EXISTS BEFORE THE WORDS LEAVE (main 12-17), unless the
        # caller already opened one for this message: a queued item and a
        # card both carry their own, and one message is one row.
        did = self._obligation_open("text", text) if obligation else None
        last = None
        try:
            for chunk in _shape_split(text, TEXT_LIMIT):
                mark = {"on": False}

                async def go(c=chunk, m=mark):
                    body = (self.DUP_MARK + "\n" + c) if m["on"] else c
                    return await self._post({
                        "messaging_product": "whatsapp",
                        "recipient_type": "individual",
                        "to": to,
                        "type": "text",
                        "text": {"preview_url": False, "body": body},
                    })

                def doubted(_why, _attempt=1, m=mark, _did=did):
                    m["on"] = True
                    self._doubt_on_row(_did, _why, attempt=_attempt)

                last = await self._retry("send", go, on_doubt=doubted)
                if last is None:
                    self._obligation_failed(did, self._last_send_error)
                    return None
        except Unconfirmed as e:
            self._obligation_failed(did, str(e))
            raise
        if last is None:
            self._obligation_failed(did, self._last_send_error)
            return None
        # a send is only sent when the server acked it with a wamid. Baileys'
        # discipline (packages/baileys/src/Socket/messages-send.ts, 20e78d4:
        # awaitServerAck / waitForAck): resolve on the server's ack, reject on
        # an error ack, and time out rather than assume. A 200 with no wamid
        # is unconfirmed - it may have gone - which is not the same as "it
        # did not go", and neither may be reported as sent (12-16).
        if not _wamid(last):
            self._obligation_failed(did, "the server answered without an ack")
            raise Unconfirmed("the server answered without an ack")
        self._obligation_settled(did)
        # a send that works is the proof a number is not dead any more
        self._clear_dead_target()
        return self._remember(text)

    async def _send_buttons(self, text: str, buttons) -> int | None:
        """Approval cards. Cloud API takes three buttons with short titles;
        anything else goes as text naming the labels, so a card is never
        silently dropped."""
        flat = list(buttons or [])
        if flat and not isinstance(flat[0], (tuple, list)):
            flat = [(str(flat[0]), str(flat[0]))]
        flat = [(str(b[0]), str(b[1])) for b in flat if len(b) == 2]
        to = self._recipient()
        if not to or not flat:
            return None
        if len(flat) > BUTTON_MAX or any(len(l) > BUTTON_TITLE
                                        for l, _ in flat):
            # the card's row is already open; a second one would be two rows
            # for one message he was sent
            return await self._send_text(
                text + "\n\n" + " / ".join(l for l, _ in flat),
                obligation=False)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": (text or "?")[:1024]},
                "action": {"buttons": [
                    {"type": "reply",
                     "reply": {"id": d[:256], "title": l}} for l, d in flat]},
            },
        }
        mark = {"on": False}

        async def go(m=mark):
            p = payload
            if m["on"]:
                p = json.loads(json.dumps(payload))
                body = p["interactive"]["body"]
                body["text"] = (self.DUP_MARK + "\n"
                                + str(body.get("text") or ""))[:1024]
            return await self._post(p)

        got = await self._retry("send", go,
                                on_doubt=lambda why, n=1: (
                                    mark.__setitem__("on", True),
                                    self._doubt_on_row(
                                        self._open_obligation, why,
                                        attempt=n)))
        if got is None:
            return None
        # an approval card is a send like any other: without a wamid we do
        # not know it arrived, and a card that silently never showed is a
        # decision he was never asked for (12-16)
        if not _wamid(got):
            raise Unconfirmed("the server answered without an ack")
        return self._remember(text)

    def _remember(self, text: str) -> int:
        """The id of a message we sent, with its words: an edit on this
        channel is a second message, and only when the words changed."""
        self._out_seq += 1
        self._out[self._out_seq] = str(text or "")
        if len(self._out) > 200:
            for k in list(self._out)[:len(self._out) - 200]:
                self._out.pop(k, None)
        return self._out_seq

    async def _upload(self, data: bytes, mime: str, name: str) -> str | None:
        url = f"{self._base()}/{self.creds.phone_number_id}/media"

        async def go():
            r = await self._client.post(
                url, data={"messaging_product": "whatsapp", "type": mime},
                files={"file": (name, data, mime)}, headers=self._auth())
            if r.status_code >= 400:
                raise RuntimeError(f"graph {r.status_code}: {_graph_err(r)}")
            return (r.json() or {}).get("id")

        return await self._retry("upload", go)

    async def _send_media(self, kind: str, payload: dict, caption: str = "",
                          name: str = "") -> int | None:
        to = self._recipient()
        if not to:
            return None
        body = {"messaging_product": "whatsapp",
                "recipient_type": "individual", "to": to, "type": kind,
                kind: dict(payload)}
        if caption and kind in ("image", "document"):
            body[kind]["caption"] = caption[:CAPTION_LIMIT]
        if name and kind == "document":
            body[kind]["filename"] = name
        got = await self._retry("send", lambda: self._post(body))
        return self._remember(caption or name) if got is not None else None

    async def send_document(self, path: str, caption: str = "",
                            name: str | None = None) -> bool:
        """One document, under the name he reads. False means it did not
        land, and the file is queued so it goes when a send works."""
        shown = (str(name or "").strip()
                 or os.path.basename(str(path)))[:120]
        if await self._send_document_once(path, caption, shown):
            return True
        self._queue({"kind": "doc", "path": str(path),
                     "name": shown, "caption": caption})
        return False

    async def _send_document_once(self, path: str, caption: str,
                                  shown: str) -> bool:
        try:
            size = os.path.getsize(path)
        except OSError as e:
            print(f"[whatsapp] cannot read {shown}: {e.strerror}",
                  flush=True)
            return False
        if size > self.file_limit:
            print(f"[whatsapp] {shown} is {size / _MB:.0f}MB and this channel "
                  f"takes up to {self.file_limit / _MB:.0f}MB in one message, "
                  "so it cannot go as a single file", flush=True)
            return False
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            print(f"[whatsapp] cannot read {shown}: {e.strerror}",
                  flush=True)
            return False
        mid = await self._upload(data, _mime(shown), shown)
        if not mid:
            print(f"[whatsapp] upload failed: {shown}", flush=True)
            return False
        got = await self._send_media("document", {"id": mid}, caption, shown)
        return bool(got)

    async def send_photo(self, path: str, caption: str = "", *a, **k) -> None:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            print(f"[whatsapp] cannot read {os.path.basename(str(path))}: "
                  f"{e.strerror}", flush=True)
            return None
        name = os.path.basename(str(path))
        cap = self.file_limit_for("image")
        if len(data) > cap:
            print(f"[whatsapp] {name} is {len(data) / _MB:.1f}MB and this "
                  f"channel takes up to {cap / _MB:.0f}MB as an image, so it "
                  "cannot go as a single photo", flush=True)
            return None
        mid = await self._upload(data, _mime(name), name)
        if not mid:
            self._queue({"kind": "photo", "path": str(path),
                         "caption": caption})
            return None
        return await self._send_media("image", {"id": mid}, caption)

    async def send_voice(self, audio: bytes, ext: str = "ogg",
                         caption: str = "", reply_to=None) -> bool:
        """A voice note. A failed upload rides the same outbox as a failed
        message: retried, ledgered, and said once when it dies (12-16)."""
        if not audio:
            return False
        mid = await self._upload(audio, "audio/ogg", f"voice.{ext or 'ogg'}")
        if mid:
            got = await self._send_media("audio", {"id": mid})
            if got and caption:
                await self._send_text(caption)
            if got:
                return True
        path = ""
        try:
            with tempfile.NamedTemporaryFile(
                    delete=False, suffix="." + (ext or "ogg")) as f:
                f.write(audio)
                path = f.name
        except OSError:
            path = ""
        if path:
            self._queue({"kind": "voice", "path": path, "caption": caption})
        return False

    async def send_album(self, paths, caption: str = "",
                         reply_to=None) -> None:
        """Cloud API has no album: the pictures go one by one, the caption
        on the first."""
        first = True
        for p in paths or []:
            await self.send_photo(p, caption if first else "")
            first = False

    async def file_bytes(self, file_id: str) -> bytes:
        """Media in: resolve the media id to its URL, then fetch it with the
        same token. Ids arrive as 'wa:<id>' from the inbound item."""
        mid = str(file_id or "")
        if mid.startswith("wa:"):
            mid = mid[3:]
        r = await self._client.get(f"{self._base()}/{mid}",
                                   headers=self._auth())
        if r.status_code >= 400:
            raise RuntimeError(f"graph {r.status_code}: {_graph_err(r)}")
        url = (r.json() or {}).get("url")
        if not url:
            raise RuntimeError("graph returned no media url")
        got = await self._client.get(url, headers=self._auth(), timeout=60)
        got.raise_for_status()
        return got.content

    # ---- the rest of the transport surface: no-ops, never errors ----

    async def react(self, message_id, emoji="\U0001f440") -> None:
        """Put a reaction on a message. Cloud API does support this - one
        POST /messages with type "reaction" - so the old no-op here was a
        capability gap described as an API limit (12-17). An empty emoji
        removes the reaction, which is the same call."""
        to = self._recipient()
        if not to or not message_id:
            return False
        payload = {"messaging_product": "whatsapp", "recipient_type":
                   "individual", "to": to, "type": "reaction",
                   "reaction": {"message_id": str(message_id),
                                "emoji": str(emoji or "")}}
        try:
            got = await self._retry("react", lambda: self._post(payload))
        except Exception as e:         # noqa: BLE001
            print(f"[whatsapp] react failed: {type(e).__name__}: {e}",
                  flush=True)
            return False
        if got is None or not _wamid(got):
            # cosmetic, but an invisible failure hid a completion-reaction
            # bug on the other door once: say it rather than swallow it
            print(f"[whatsapp] react on {message_id} unconfirmed", flush=True)
            return False
        return True

    async def typing(self) -> None:
        return None

    def typing_start(self) -> None:
        return None

    async def typing_stop(self) -> None:
        return None

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        return None

    async def edit_message(self, message_id, text: str,
                           verbatim: bool = False) -> int | None:
        """The same rule the other door follows, in the shape this channel
        has. Cloud API has no edit - one operation, POST /messages, and no
        way to change a message already sent - so a closeout is said in the
        shortest honest way: the words the line gained, not the whole line
        again (12-16). A line that gained nothing says nothing."""
        text = str(text or "").strip()
        if not text:
            return None
        old = self._out.get(message_id)
        if old == text:
            return None                  # already says this: nothing to send
        if verbatim:
            return await self._send_text(text)
        head, _, gained = text.partition(" - ")
        if old and gained and old.startswith(head):
            # the line that closed is the first sentence of what he read:
            # "Researching that now" closes the receipt that goes on to say
            # when the result will come (12-16)
            tail = gained.strip(" \t-\u2013\u2014:.,")
            if not tail:
                return None              # the edit changed nothing to say
            line = tail[0].upper() + tail[1:]
            if not line.endswith("."):
                line += "."
            return await self._send_text(line)
        return await self.send(text)

    async def setup(self) -> None:
        return None


class ChannelTG:
    """The agent keeps talking to one `tg` object. When WhatsApp is running,
    a turn that came in on WhatsApp is answered on WhatsApp; everything else
    keeps going where it went before. Same wrapper idea as mirror.MirrorTG,
    which does this for the app's stream."""

    def __init__(self, real, wa: WhatsApp, default: str = "telegram",
                 default_of=None):
        self._real = real
        self._wa = wa
        self._default = default if default in ("telegram", "whatsapp") \
            else "telegram"
        # where he is right now, asked at send time: one conversation, two
        # doors, and a worker result goes to the door he last came through
        self._default_of = default_of

    def __getattr__(self, name):
        return getattr(self._real, name)

    def channel_now(self) -> str:
        if self._default_of is not None:
            try:
                got = str(self._default_of() or "")
                if got in ("telegram", "whatsapp"):
                    return got
            except Exception:      # noqa: BLE001 - a guess beats no reply
                pass
        return self._default

    def _wa_turn(self) -> bool:
        return (CHANNEL.get() or self.channel_now()) == "whatsapp"

    @property
    def file_limit(self) -> int:
        """The cap of the door in play: the two channels take different
        sizes, and the number in the message has to be the one checked
        (12-16)."""
        if self._wa_turn():
            return self._wa.file_limit
        return int(getattr(self._real, "file_limit", 0) or 0)

    async def send(self, text, reply_to=None, buttons=None):
        if self._wa_turn():
            return await self._wa.send(text, reply_to=reply_to,
                                       buttons=buttons)
        return await self._real.send(text, reply_to=reply_to, buttons=buttons)

    async def send_document(self, path, caption="", name=None):
        if self._wa_turn():
            return await self._wa.send_document(path, caption, name=name)
        return await self._real.send_document(path, caption, name=name)

    async def send_photo(self, path, caption="", *a, **k):
        if self._wa_turn():
            return await self._wa.send_photo(path, caption, *a, **k)
        return await self._real.send_photo(path, caption, *a, **k)

    async def send_voice(self, audio, ext="ogg", caption="", reply_to=None):
        if self._wa_turn():
            return await self._wa.send_voice(audio, ext, caption, reply_to)
        return await self._real.send_voice(audio, ext, caption, reply_to)

    async def send_album(self, paths, caption="", reply_to=None):
        if self._wa_turn():
            return await self._wa.send_album(paths, caption, reply_to)
        return await self._real.send_album(paths, caption, reply_to)

    async def react(self, message_id, emoji="\U0001f440"):
        if self._wa_turn():
            return await self._wa.react(message_id, emoji)
        return await self._real.react(message_id, emoji)

    async def typing(self):
        if self._wa_turn():
            return None
        return await self._real.typing()

    def typing_start(self):
        if self._wa_turn():
            return None
        return self._real.typing_start()

    async def typing_stop(self):
        if self._wa_turn():
            return None
        return await self._real.typing_stop()

    async def answer_callback(self, callback_id, text=""):
        if self._wa_turn():
            return None
        return await self._real.answer_callback(callback_id, text)

    async def edit_message(self, message_id, text, verbatim=False):
        if self._wa_turn():
            # this channel cannot rewrite a message: the corrected line goes
            # out as its own message, once, only if the words changed
            return await self._wa.edit_message(message_id, text, verbatim)
        return await self._real.edit_message(message_id, text, verbatim)

    async def file_bytes(self, file_id):
        if isinstance(file_id, str) and file_id.startswith("wa:"):
            return await self._wa.file_bytes(file_id)
        return await self._real.file_bytes(file_id)


def register(app) -> WhatsApp | None:
    """Build the channel for an agent, or return None and say why once.

    Called from Stick.__init__ when config has whatsapp.enabled. Nothing here
    raises: a channel that cannot run must never take the agent down with it.
    """
    cfg = app.cfg
    try:
        creds = load_credentials(cfg)
    except Exception as e:             # noqa: BLE001
        print(f"[whatsapp] not started: cannot read its credentials "
              f"({type(e).__name__})", flush=True)
        return None
    if not creds.ready:
        print(f"[whatsapp] not started: missing {', '.join(creds.missing)} "
              f"(put them in the Messaging page or the env file; nothing "
              f"else is affected)", flush=True)
        return None
    if not creds.allowed:
        # a webhook with no allowlist answers nobody: say so instead of
        # running a channel that silently drops every message
        print("[whatsapp] not started: no allowed numbers (the allowlist is "
              "what makes a sender the owner)", flush=True)
        return None
    if not creds.verify_token:
        print("[whatsapp] no verify token set: Meta's GET handshake will be "
              "refused until one is", flush=True)
    wa = WhatsApp(creds, app.store, on_message=app.handle,
                  host=getattr(cfg, "whatsapp_host", HOST),
                  port=getattr(cfg, "whatsapp_port", PORT),
                  path=getattr(cfg, "whatsapp_path", PATH))
    print(f"[whatsapp] ready: {len(creds.allowed)} number(s) allowed",
          flush=True)
    return wa
