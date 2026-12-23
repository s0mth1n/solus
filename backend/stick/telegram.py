"""Telegram Bot API client: long polling in, plain messages and documents out.

Raw HTTP, no framework. One chat (the owner's) is all we serve.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time

from collections import deque

import re as _re

import httpx

from . import style, vision
from .msgshape import _cut_to, utf16
from .redact import redact_literals
from .visible import scrub_ids, strip_placeholders

# The Bot API base. STICK_TG_API points the client at a stand-in (the smoke
# test's local stub); production never sets it.
API = os.environ.get("STICK_TG_API", "https://api.telegram.org").rstrip("/")

TYPING_RESEND = 4.0    # the action expires server-side after ~5s
TYPING_CAP = 300.0     # O: hard cap 5 min, whatever the caller does


_INTERNAL_MARKERS = _re.compile(
    r"(?i)\b(?:STATUS|Need_access|need_access|BLOCKED)\s*:")
_DANGLING = _re.compile(r"(?i)^\s*(?:that|it|this|those|these|they)\b")


_POINTS_BACK = _re.compile(
    r"(?i)^\s*(?:that|it|this|those|these|they)\b")

#: the longest text that may be MERGED onto the message before it. A merge
#: exists so a one-line follow-up ("that's the one I meant") does not arrive as
#: its own bubble. It is not a delivery path: see _mergeable.
MERGE_MAX = 120


# Telegram's caption cap, in UTF-16 code units like its 4096 for text (12-19)
CAPTION_LIMIT = 1024


def _caption_parts(caption) -> tuple[str, str]:
    """A caption as (what fits on the file, what follows as text).

    CAPTIONS ARE COUNTED IN UNITS (12-19): the cut was caption[:1000] in
    Python characters, so 700 emoji (1,400 units) went over Telegram's 1024
    and the API refused the file itself; and a long plain caption lost its
    tail with nothing said. The head now fits in units, is cut between
    characters (never inside a surrogate pair) at a space where one is near,
    and the rest is returned so the caller sends it rather than drops it.
    """
    caption = str(caption or "").replace("\x00", "")
    if utf16(caption) <= CAPTION_LIMIT:
        return caption, ""
    # one unit kept for the ellipsis that says the caption goes on
    cut = _cut_to(caption, CAPTION_LIMIT - 1)
    space = max(caption.rfind(" ", 0, cut + 1), caption.rfind("\n", 0, cut + 1))
    if space > cut // 2:
        cut = space
    rest = caption[cut:].strip()
    if not rest:
        return caption[:cut].rstrip(), ""
    # The rest opens with the same ellipsis, so it reads as the caption's
    # continuation, and send()'s rules for a fresh message (capitalise the
    # first letter, drop an opening pronoun) leave its first word alone.
    return caption[:cut].rstrip() + "\u2026", "\u2026" + rest


def _points_back(text: str) -> bool:
    """Whether a message's first words point at an earlier message."""
    t = str(text or "").strip()
    return bool(_POINTS_BACK.match(t))


# what we are doing, not what is true about his request: "Delegating
# flight search to PDF generation. The PDF will appear here when it's
# done." is a narration of our machinery, and he is not watching a build
# (live 12-10)
_NARRATION = _re.compile(
    r"(?i)\bdelegat\w*\b[^.!?\n]{0,60}\b(?:to|for)\b[^.!?\n]{0,40}"
    r"\b(?:generation|generating|sub-?task|another agent|a worker)\b"
    r"|\bthe (?:pdf|file|document|report) will (?:appear|show up|be "
    r"ready|land)\b"
    r"|\bI(?:'ll| will) (?:let you know|ping you) (?:once|when) (?:it|that)"
    r"(?:'s| is) (?:done|ready|finished)\b")


def _drop_narration(text: str) -> str:
    """Sentences that describe our own steps go: a message about the work
    is not a message about his request.

    Two guards, because there are two shapes. _NARRATION holds the narrow
    phrasings this file already knew ("delegating ... to a worker", "the PDF
    will appear", "I'll let you know once it's done"); style.narrates_machinery
    holds the vocabulary - agent, worker, tool call, MCP, prompt - in a
    sentence that is about us doing it, and a line that opens with a step
    label. Neither fires on a sentence that merely uses the word."""
    out = []
    for ln in str(text or "").split("\n"):
        if not ln.strip():
            # a blank line is the reader's paragraph break, not our prose:
            # dropping it ran every multi-paragraph reply together
            out.append("")
            continue
        parts = _re.split(r"(?<=[.!?])\s+", ln)
        kept = [p for p in parts
                if not _NARRATION.search(p)
                and not style.narrates_machinery(p)]
        if len(kept) != len(parts):
            ln = " ".join(kept).strip()
        if ln:
            out.append(ln)
    return "\n".join(out)


def outgoing_text(text: str) -> str:
    """Every string that leaves for the owner, made fit to read. It drops
    bold markers and our internal markers, drops a line that is nothing
    but narration, turns "A; B" into two sentences, capitalises a
    lowercase first letter, and drops an opening pronoun pointing at an
    earlier message only where it is unambiguous: the pronoun followed by
    a comma, or a line of four words or fewer. A longer line keeps its
    opening pronoun - the strip is narrow on purpose, because cutting a
    pronoun out of a full sentence changes what it says."""
    t = str(text or "")
    # bold markers are NOT stripped here any more: _md_to_html renders them
    # as <b>...</b> for the rich message and _plain strips them for the
    # fallback.  Stripping them here meant the renderer never saw them, so
    # "hello **world** <tag>" went out as "Hello world &lt;tag&gt;" with the
    # bold silently lost.
    # our own bookkeeping never leaves, in a message or a line of one
    t = "\n".join(ln for ln in t.split("\n")
                   if not _INTERNAL_MARKERS.search(ln))
    t = _re.sub(r"(?i)\s*\(part of this is unfinished\.?\)", "", t)
    t = _drop_narration(t)
    # "A; B" is two fragments joined by a semicolon: they become two
    # sentences rather than one machine-sounding line
    t = _re.sub(r";\s+", ". ", t)
    t = _re.sub(r"(?<=\.)\s+([a-z])",
                lambda m: " " + m.group(1).upper(), t)
    # a line that was nothing but narration leaves no gap where it stood
    t = _re.sub(r"\n{3,}", "\n\n", t)
    t = t.strip()
    if not t:
        return t
    if _DANGLING.match(t) and (_re.match(r"(?i)^\s*\w+\s*,", t)
                               or len(t.split()) <= 4):
        # drop the pronoun rather than the message: "that, researching"
        # is a status about the work, and it reads on its own without it
        t = _re.sub(r"(?i)^\s*(?:that|it|this|those|these|they)\b[\s,:.-]*",
                   "", t).strip()
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    return t


_TG_COMMAND = _re.compile(r"[a-z0-9_]{1,32}")


#: their default cap, kept for reliability rather than the API ceiling: the
#: Bot API takes 100 BotCommands but a large payload can fail, so the menu
#: stops at 60 and a configured value is clamped to 1..100 (find 35, 12-17,
#: hermes-agent f19ebcf user-guide/messaging/telegram.md "Command menu
#: priority and cap")
MENU_MAX = 60
MENU_HARD = 100

#: the inline picker's page, and the most results one answer may carry
INLINE_PAGE = 50
INLINE_MAX = 50


def bot_commands(catalog, max_commands=None, priority=()) -> list[dict]:
    """The menu Telegram shows when he types /: the catalog, cut to what the
    Bot API accepts.

    A command is 1-32 characters of lowercase letters, digits and
    underscores, and one bad entry fails the whole setMyCommands call, so a
    hyphenated name (/memory-log, /memory-restore, /prune-report) stays out
    of the menu and is still reachable by typing it.

    Capped at MENU_MAX, with the commands named in `priority` taking the
    first slots (their rule, and the reason it exists: without an order the
    trim is arbitrary, so a command can vanish from the menu for no reason
    he can see). Today the catalog is 45, so nothing is trimmed - the cap
    and the order are here for the day it is not."""
    out = []
    for name, _usage, summary, _mobile in catalog:
        command = name.lstrip("/")
        if _TG_COMMAND.fullmatch(command) and 1 <= len(summary) <= 256:
            out.append({"command": command, "description": summary})
    cap = MENU_MAX if max_commands is None \
        else max(1, min(int(max_commands), MENU_HARD))
    first = {str(n).lstrip("/") for n in priority}
    if first:
        out.sort(key=lambda c: 0 if c["command"] in first else 1)
    return out[:cap]


def inline_results(catalog, query, offset=0, priority=()):
    """The picker Telegram's inline mode gives, over the whole catalog.

    Their shape: the first word filters by command name or summary, and
    everything after it is carried into the sent command as its argument, so
    `@bot plan migrate auth` sends `/plan migrate auth`. Nothing is capped
    here that the menu caps - this is where a command the menu trimmed stays
    reachable - and the answer is paged at INLINE_PAGE."""
    q = (query or "").strip()
    head, _sp, rest = q.partition(" ")
    head = head.lstrip("/").lower()
    out = []
    for name, _usage, summary, _mobile in catalog:
        command = name.lstrip("/")
        if not _TG_COMMAND.fullmatch(command) or not (1 <= len(summary) <= 256):
            continue
        if head and head not in command and head not in summary.lower():
            continue
        text = "/" + command + ((" " + rest) if rest else "")
        out.append({"type": "article", "id": command,
                    "title": "/" + command, "description": summary,
                    "input_message_content": {"message_text": text}})
    first = {str(n).lstrip("/") for n in priority}
    if first:
        out.sort(key=lambda r: 0 if r["id"] in first else 1)
    start = max(0, int(offset or 0))
    page = out[start:start + INLINE_PAGE]
    nxt = str(start + INLINE_PAGE) if len(out) > start + INLINE_PAGE else ""
    return page, nxt


def forward_origin(m: dict, owner_id=None):
    """Who a forwarded message came from, or None when it is not a forward.

    Bot API 7+ says it in forward_origin (user, hidden_user, chat, channel);
    older servers and older recorded updates use forward_from,
    forward_from_chat, forward_sender_name and forward_date; a channel post
    copied into its linked group is is_automatic_forward. His own earlier
    message forwarded back is his own words, so it is not a forward here.
    An empty string means forwarded, sender not named (12-19, row 116).
    """
    if not isinstance(m, dict):
        return None
    fo = m.get("forward_origin")
    if isinstance(fo, dict):
        typ = fo.get("type")
        if typ == "user":
            u = fo.get("sender_user") or {}
            if owner_id is not None and u.get("id") == owner_id:
                return None
            return " ".join(x for x in (u.get("first_name"), u.get("last_name"))
                            if x) or u.get("username") or ""
        if typ == "hidden_user":
            return fo.get("sender_user_name") or ""
        chat = fo.get("sender_chat") or fo.get("chat") or {}
        return chat.get("title") or chat.get("username") or ""
    u = m.get("forward_from")
    if isinstance(u, dict):
        if owner_id is not None and u.get("id") == owner_id:
            return None
        return " ".join(x for x in (u.get("first_name"), u.get("last_name"))
                        if x) or u.get("username") or ""
    c = m.get("forward_from_chat")
    if isinstance(c, dict):
        return c.get("title") or c.get("username") or ""
    if m.get("forward_sender_name"):
        return str(m["forward_sender_name"])
    if m.get("forward_date") or m.get("is_automatic_forward"):
        return ""
    return None


class Telegram:
    #: the longest one getUpdates may take end to end: the long poll asks for
    #: 30s, so this leaves room for the round trip and nothing else
    POLL_TOTAL_S = 45.0
    #: 409s in a row ridden out before one is a death: after a restart the old
    #: process's long poll can hold the bot for up to 30s, and the backoff
    #: below covers that (5+10+15+20s) before a conflict is called real
    POLL_CONFLICT_GRACE = 4

    def __init__(self, token: str, allowed_users: list[int], store=None,
                 pairing=None, unknown: str = "pair"):
        self.token = token
        self.static_ids = list(allowed_users)
        self.static_allowed = set(allowed_users)
        self.static_order = list(allowed_users)   # the configured order, kept
        self.pairing = pairing
        # what an unknown sender gets: "pair" (a pairing code the owner can
        # approve, the app's own onboarding) or "silent" (nothing at all,
        # which is what config.yaml defaults to for a deploy). The main
        # process passes cfg.telegram_unknown_senders.
        self.unknown = unknown if unknown in ("silent", "pair") else "pair"
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=15.0))
        self._store = store
        self._offset = int(store.kv_get("tg_offset", "0")) if store else 0
        self._fails = 0
        self._conflicts = 0           # 409s in a row on the long poll
        self._poll_err_said = ""      # the poll failure already logged
        self._last_poll_ok = 0.0      # wall clock of the last answered poll
        # words a failed send kept: they go out again as soon as the
        # channel answers, with a line that says what happened (12-16).
        # Kept in the store, not in memory: a restart is exactly when an
        # undelivered message is most likely to be lost.
        self._outbox: list[str] = self._load_outbox()
        # a restart is the one moment that knows an outage ended, so it is
        # the only thing allowed to abandon a stale row (12-16)
        self._sweep_stale()
        self._outbox_note = bool(self._outbox)
        # ---- what reached him, per turn (main 12-17) ----
        # sent_this_turn counts REAL sends, not merges. A merge is an edit of a
        # message he already read, so a turn that only merged sent him nothing
        # new - and on the box such a turn ended with no message at all.
        self._turn = 0
        self._last_turn = -1
        self.sent_this_turn = 0
        self.merged_this_turn = 0
        #: the inbound message the last real send answered. THE TURN IS A FACT
        #: ABOUT THE MESSAGE, NOT A COUNTER (gate 12-17): keying the merge on a
        #: turn number meant every path that answers before the turn body - a
        #: plain "what time is it?" answered in place - shared turn 0, so the
        #: same-turn rule said yes and the second answer EDITED the first. A
        #: message id cannot be forgotten by a path that never runs.
        self._last_reply_to = None
        #: the chat the last real send went to. A merge must never cross chats:
        #: keyed on the message id alone, a follow-up meant for one audience
        #: EDITED the message another audience was reading and the second chat
        #: received nothing (gate 12-17). Words written for one person landing
        #: in front of another is the worst error there is, because he cannot
        #: see it happen.
        self._last_chat = None
        # why the last send failed, as the transport said it: a flood wait
        # and a dead target are different failures and a retry policy can
        # only tell them apart if the real error is kept (12-16)
        self._last_error = ""
        #: whether the last failure may have been a delivery: a send that
        #: cannot tell "it did not leave" from "it left and the answer never
        #: came" must not queue the words for a second attempt (12-17)
        self._last_ambiguous = False
        # the obligation row of the send in flight, and the row a failed
        # send hands to whoever queues or doubts it (main 12-17)
        self._open_obligation: int | None = None
        self._last_obligation: int | None = None
        # the client proved the request was never written (main 12-17)
        self._last_never_left = False
        #: sends that may have landed and are never retried, so the next turn
        #: that reaches him can say so once (12-17). A ledger row is not a
        #: message: he reads the chat, not /deliveries.
        self._unconfirmed: list[dict] = []
        # and the ones the last process died holding: they are the same doubt,
        # found at the only moment that can still find them (main 12-17)
        self._sweep_in_flight()
        # A DOUBT OUTLIVES THE PROCESS THAT FELT IT (main 12-17). The row is in
        # the store and the sentence was in memory, so a restart after an
        # ambiguous failure forgot to tell him at all - the record knew and he
        # never heard. Every untold doubt is loaded here; the sentence is said
        # by the next send that WORKS (see _report_unconfirmed), never at boot,
        # because at boot the channel is exactly what is in doubt.
        self._load_untold_doubts()
        self._flushing = False
        self.chat_id: int | None = None
        if store:
            saved = store.kv_get("tg_chat_id")
            if saved:
                self.chat_id = int(saved)
        self._chats: dict[int, int] = {}
        if store:
            try:
                self._chats = {int(k): int(v) for k, v in json.loads(
                    store.kv_get("tg_chat_ids") or "{}").items()}
            except Exception:      # noqa: BLE001 - a bad row is not a crash
                self._chats = {}
            if self.chat_id is None and self._chats:
                # with more than one allowed id the single-id rule below
                # cannot apply, and a proactive line had no chat at all:
                # the first allowed id that has ever spoken is the primary
                for uid in self.allowed:
                    if uid in self._chats:
                        self.chat_id = self._chats[uid]
                        break
        if self.chat_id is None and len(self.allowed) == 1:
            # a private chat with a bot has the user's id as its chat id, so
            # boot-time sends work before the first incoming message
            self.chat_id = next(iter(self.allowed))
        self.bot_username = ""
        # forum topics: the thread of the inbound message being answered;
        # every outbound payload carries it while set (P3)
        self.thread_id: int | None = None
        self._albums: dict[str, dict] = {}   # media_group_id -> buffered items
        # group observe mode (Hermes): a rolling per-chat buffer of
        # unmentioned group messages, in memory only and never persisted
        # (other people's words), so a mention lands with context
        self._group_buf: dict[int, deque] = {}
        self._typing_task: asyncio.Task | None = None
        self._typing_stop = asyncio.Event()

    async def close(self) -> None:
        await self._client.aclose()

    GROUP_BUF_MAX = 50            # rolling lines per group chat
    GROUP_BUF_TTL = 2 * 3600      # older lines are dropped on read

    def _threaded(self, payload: dict) -> dict:
        """Forum topics (P3): the inbound thread id rides every outbound
        payload while set, so replies land in the topic they came from."""
        if self.thread_id:
            payload["message_thread_id"] = self.thread_id
        return payload

    def _group_buf_note(self, cid: int, frm: dict, text: str) -> None:
        name = (frm.get("first_name") or frm.get("username")
                or "someone")
        buf = self._group_buf.setdefault(
            cid, deque(maxlen=self.GROUP_BUF_MAX))
        buf.append((time.time(), f"{name}: {text[:200]}"))

    def _group_log(self, chat, frm, text, mid, when=None) -> None:
        """Every group message it was present for, as a row.

        This is the record "what did I miss" is answered from (stick/groups).
        It never touches his private memory or his chat history.
        """
        if not self._store or not str(text or "").strip():
            return
        # only people this group allows, and only once he has enabled it: a
        # stranger's message still creates no row of any kind
        try:
            from . import groups as _grp
            row = self._store.group_get(int(chat.get("id")))
            if not row or not row.get("enabled"):
                return
            uid = frm.get("id")
            if uid != self.owner_id and not _grp.may_trigger(row, uid):
                return
        except Exception:
            return
        name = (frm.get("first_name") or frm.get("username") or "someone")
        try:
            self._store.group_log_add(
                int(chat.get("id")), mid, frm.get("id"), name,
                str(text)[:1000], ts=float(when) if when else None)
        except Exception:      # noqa: BLE001 - the log never breaks a turn
            pass

    def _group_buf_drain(self, cid) -> list[str]:
        """The context a mention/reply turn gets: buffered lines younger
        than the TTL, delivered once (the buffer clears on drain)."""
        buf = self._group_buf.pop(cid, None)
        if not buf:
            return []
        now = time.time()
        return [ln for ts, ln in buf if now - ts < self.GROUP_BUF_TTL]

    def _url(self, method: str) -> str:
        return f"{API}/bot{self.token}/{method}"

    async def _post(self, method: str, **kwargs) -> dict:
        # A CONNECTION THAT WAS NEVER MADE IS NOT A SEND IN DOUBT (main 12-17).
        # The client raises these before a single byte of the request has
        # been written: no connection, no DNS answer, no TLS handshake, no
        # route. Nothing can have reached the platform, so the failure is a
        # plain retry rather than "it may have landed" - the other reading
        # leaves a box with no network retrying nothing and telling nobody.
        # Every other error stays in doubt: a read timeout after the request
        # was accepted proves nothing.
        try:
            r = await self._client.post(self._url(method), **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout,
                httpx.ProxyError):
            self._last_never_left = True
            raise
        except httpx.HTTPError:
            self._last_never_left = False
            raise
        # AN ANSWER THAT IS NOT JSON IS A FAILED CALL, SAID AS ONE (12-19).
        # An overloaded front end answers 502 with an HTML page; r.json() on
        # it raised a JSONDecodeError that poll() does not catch, so a passing
        # 502 counted as a poller death and he was told "Expecting value: line
        # 1 column 1 (char 0)". The status goes in the words, so the send
        # path's doubt rule (may_have_landed) still reads a 5xx as a 5xx.
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError(
                f"telegram {method} failed: HTTP {r.status_code}, the answer "
                "was not JSON") from None
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method} failed: {str(data)[:200]}")
        return data["result"]

    # ---- the bot's own status line (find 37, 12-17) ---------------------
    # PORTED SHAPE, read at hermes-agent f19ebcf:
    # apps/docs/content/en/user-guide/messaging/telegram.md, "Online/Offline
    # status indicator". The Bot API exposes no presence dot for bots, so the
    # closest surface is the bot's short description: set to Online when the
    # gateway connects and Offline on a clean shutdown, off by default because
    # it mutates the bot's global profile, and the owner's own text is read and
    # saved BEFORE the first Online so it can be put back. If the text cannot
    # be read, no status is written that run - the same rule as theirs.
    STATUS_KEY = "tg_short_description"

    def _status_on(self) -> bool:
        return bool(getattr(self, "status_indicator", False))

    async def status_connect(self) -> None:
        """Online at connect, or the owner's text back when the flag is off."""
        saved = None
        try:
            saved = self._store.kv_get(self.STATUS_KEY) if self._store else None
        except Exception:
            saved = None
        if not self._status_on():
            if saved:
                # the flag was turned off since: put his own words back once
                try:
                    await self._post("setMyShortDescription",
                                     json={"short_description": saved})
                    self._store.kv_set(self.STATUS_KEY, "")
                except Exception as e:      # noqa: BLE001 - never blocks boot
                    print(f"[status] restore failed: {e}", flush=True)
            return
        if saved is None:
            try:
                cur = await self._post("getMyShortDescription")
                text = ""
                if isinstance(cur, dict):
                    text = str(cur.get("short_description") or "")
                if self._store:
                    self._store.kv_set(self.STATUS_KEY, text)
            except Exception as e:          # noqa: BLE001
                print(f"[status] could not save his text, so no status: {e}",
                      flush=True)
                return
        try:
            await self._post("setMyShortDescription",
                             json={"short_description": "Online"})
        except Exception as e:              # noqa: BLE001
            print(f"[status] online failed: {e}", flush=True)

    async def status_offline(self) -> None:
        """Offline on a clean stop. A hard crash leaves the last known text,
        which is the inherent limit of a profile line (their note, kept)."""
        if not self._status_on():
            return
        try:
            await self._post("setMyShortDescription",
                             json={"short_description": "Offline"})
        except Exception as e:              # noqa: BLE001
            print(f"[status] offline failed: {e}", flush=True)

    async def setup(self) -> None:
        """Bot identity + slash-command menu. Called once at startup."""
        # anything a failed send kept before the last restart goes out now
        try:
            await self._flush_outbox()
        except Exception:          # noqa: BLE001 - boot never fails on this
            pass
        try:
            me = await self._post("getMe")
            # A BODY THAT IS NOT A BOT OBJECT MUST NOT BE AN ATTRIBUTEERROR
            # (12-17). A stand-in API answered {"ok": true, "result": true}
            # and the boot path died on me.get("username") with nothing said
            # about what came back. A proxy, a captive portal or an API change
            # produce the same shape, so say what arrived and carry on booting:
            # setup() already treats a failed getMe as "no username yet".
            if not isinstance(me, dict) or not isinstance(me.get("username"), str):
                raise RuntimeError(
                    "getMe answered "
                    f"{type(me).__name__} {str(me)[:80]!r}, not a bot object "
                    "(check the token and STICK_TG_API)")
            self.bot_username = me.get("username", "")
            # TWO COMMANDS, TELEGRAM ONLY (F of the no-commands plan, 12-21).
            # The owner's rule: /start and /help, the way Instinct's own bot
            # has them, and nothing on any other surface. The menu is built
            # from Stick.COMMANDS, which holds exactly those two, so this call
            # and the catalog cannot disagree - and it clears whatever an
            # earlier boot registered.
            from .agent import Stick as _Stick
            await self._post("setMyCommands",
                             json={"commands": bot_commands(_Stick.COMMANDS)})
        except (httpx.HTTPError, RuntimeError) as e:
            print(f"[setup] {e}", flush=True)
        try:
            await self.status_connect()
        except Exception as e:              # noqa: BLE001 - boot never fails
            print(f"[setup] status: {e}", flush=True)

    @property
    def owner_id(self) -> int | None:
        """The one owner: the first configured id, else the person paired
        first. Only the owner's messages set the chat replies go to."""
        if self.static_ids:
            return self.static_ids[0]
        return self.pairing.owner() if self.pairing is not None else None

    @property
    def allowed(self) -> set:
        """Configured ids, or (when none) the single paired owner."""
        if self.static_allowed:
            return set(self.static_allowed)
        o = self.owner_id
        return {o} if o is not None else set()

    def _note_stranger(self, uid) -> None:
        """One log line for a message from an id that is not on the
        allowlist: the id and the time, never the text. It is how a wrong
        allowlist number gets found - the bot stays silent for its owner,
        and the log names the id that actually messaged, so the fix is one
        line in stick.env rather than a guess. `stick-ctl logs` shows it."""
        when = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime())
        print(f"[telegram] stranger message from id={uid} at={when} "
              f"(not on the allowlist: ignored)", flush=True)

    async def _pair_greeting(self, m: dict) -> None:
        """An unknown person in a private chat: give them a pairing code
        (rate limited) so the owner can approve them from the app. In
        silent mode (a deploy) they get nothing: no code, no notice."""
        if self.unknown != "pair":
            return
        frm = m.get("from") or {}
        chat = m.get("chat") or {}
        if self.pairing is None or chat.get("type", "private") != "private" \
                or frm.get("is_bot") or frm.get("id") is None:
            return
        code = self.pairing.request(
            int(frm["id"]), (frm.get("first_name") or frm.get("username")
                             or ""), owner_exists=self.owner_id is not None)
        if not code:
            # An owner already exists: Hermes's one-time decline. Say the
            # bot is private (rate limited) instead of leaving silence.
            if self.owner_id is not None \
                    and self.pairing.decline_notice(int(frm["id"])):
                await self._post_quiet("sendMessage", json={
                    "chat_id": chat.get("id"),
                    "text": "This bot is private. Only its owner can use it."})
            return
        print(f"[telegram] pairing request from user {frm['id']}", flush=True)
        await self._post_quiet("sendMessage", json={
            "chat_id": chat.get("id"),
            "text": f"Hi. To use this bot, ask the owner to approve code "
                    f"{code} in the Stick app. It expires in an hour."})

    def remember_chat(self, user_id, chat_id) -> None:
        """Keep one chat id per allowed id that has messaged the bot."""
        try:
            if self._store is None or user_id is None or chat_id is None:
                return
            if self.static_allowed and int(user_id) not in self.allowed:
                return
            self._chats[int(user_id)] = int(chat_id)
            self._store.kv_set("tg_chat_ids", json.dumps(
                {str(k): v for k, v in self._chats.items()}))
        except Exception:          # noqa: BLE001 - a chat id is never the job
            pass

    def known_chats(self) -> list:
        """Every chat a proactive notice can reach, in allowlist order."""
        out: list = []
        order = list(self.static_order) or sorted(self.allowed)
        for uid in order:
            cid = self._chats.get(int(uid))
            if cid is not None and cid not in out:
                out.append(cid)
        if not out and self.chat_id is not None:
            out.append(int(self.chat_id))
        return out

    async def send_proactive(self, text, skip_chat=None, trace=None,
                             **kw) -> int:
        """One notice to every allowed account that has a chat; returns how
        many chats it reached. Nothing is invented when none is known.

        skip_chat leaves one chat out, for the caller whose own reply already
        answered there (main 12-16: the fan-out lives here so a caller does
        not need its own loop over the chats, which is how one of them ended
        up going round the funnel)."""
        ids = self.known_chats()
        if not ids:
            return 0
        sent = 0
        keep = self.chat_id
        try:
            for cid in ids:
                if skip_chat is not None and int(cid) == int(skip_chat):
                    continue
                self.chat_id = cid
                try:
                    if await self.send(text, **kw):
                        sent += 1
                except Exception as e:  # noqa: BLE001 - one chat never blocks
                    # A CHAT THAT COULD NOT BE TOLD IS IN THE TRACE (main
                    # 12-16): one chat never blocks another, but a notice that
                    # reached one chat of two must be visible rather than
                    # inferred from the absence of a message.
                    if trace is not None:
                        try:
                            trace("proactive_send_failed", chat=cid,
                                  err=type(e).__name__)
                        except Exception:   # noqa: BLE001
                            pass
                    continue
        finally:
            self.chat_id = keep
        return sent

    def _note_poll(self) -> None:
        """A health check reads this from the store: proof the long poll is
        live. At most one write every 20s, so a 30s poll costs one row."""
        if not self._store:
            return
        now = time.time()
        if now - getattr(self, "_poll_note", 0.0) < 20:
            return
        self._poll_note = now
        try:
            self._store.kv_set("tg_last_poll", f"{now:.3f}")
        except Exception:        # noqa: BLE001 - health is never the job
            pass
        try:
            # proof of presence for a group digest: a hole in these beats is
            # how it knows it was not there for part of a window
            self._store.presence_add(now)
        except Exception:        # noqa: BLE001
            pass

    def can_poll(self) -> bool:
        """Whether this client has a token to poll with at all (12-21).

        NOT "is the token good" - that is the Bot API's answer, and the
        supervisor's ladder is what says "check the token in stick.env". This
        is the fact that needs no network: a client built with no token cannot
        get an update, so starting its poller only puts a 401 in flight. It is
        what keeps a runner that cannot have a token from starting one (#465).
        """
        return bool(str(getattr(self, "token", "") or "").strip())

    @property
    def poll_failures(self) -> int:
        """Failed getUpdates round-trips since the last answered one.

        poll() returns [] both for "Telegram answered, nothing new" and for
        "the network is down, backed off": this is how a caller tells the
        two apart, so /status is not "up" through an outage (12-19)."""
        return self._fails

    @property
    def poll_error(self) -> str:
        """The cause of the current poll failure ("ConnectError",
        "HTTP 502"), empty once a poll is answered (12-19)."""
        return self._poll_err_said

    async def poll(self) -> list[dict]:
        """Long-poll once; returns normalized incoming messages."""
        try:
            # A TOTAL DEADLINE, NOT PER-OPERATION TIMEOUTS (main 12-16): a
            # read that never returns never raises, so a hung TLS connection
            # to the Bot API held the poll open for minutes while the process
            # looked healthy. The client's timeouts are per operation; this
            # caps the whole request however it stalls.
            # WHICH NUMBER FIRES FIRST IS NOT A COINCIDENCE (main 12-16):
            # the client's per-operation timeout and this cap were both 45,
            # so on a hard stall either could win. The request's own timeout
            # is now twice the cap, so the cap is unambiguously the thing
            # that ends a stalled poll; the client's general timeouts still
            # govern every other request.
            updates = await asyncio.wait_for(
                self._post(
                    "getUpdates",
                    # EVERY KIND poll() ACTS ON IS ASKED FOR (12-19): this
                    # list is a filter on Telegram's side, and my_chat_member
                    # was handled below but never listed, so being added to
                    # or removed from a group never arrived on the real API.
                    json={"offset": self._offset, "timeout": 30,
                          "allowed_updates": ["message", "edited_message",
                                              "callback_query",
                                              "inline_query",
                                              "my_chat_member"]},
                    timeout=httpx.Timeout(self.POLL_TOTAL_S * 2,
                                          connect=15.0),
                ),
                timeout=self.POLL_TOTAL_S)
        except (asyncio.TimeoutError, httpx.HTTPError, RuntimeError) as e:
            self._fails += 1
            # A REFUSAL THAT NEVER HEALS IS NOT A BLIP (12-19). Every failure
            # used to be swallowed here in silence, so a revoked token or a
            # second process on the same bot left no log line, the supervisor
            # saw an empty round-trip every minute, and /status said "up".
            # Each distinct cause is now logged once, and the two that waiting
            # cannot fix are raised as deaths for the supervisor to count and
            # report; it owns the wait, so nothing sleeps before the raise.
            code = _api_error_code(e)
            self._conflicts = self._conflicts + 1 if code == 409 else 0
            cause = (f"HTTP {code}" if code else type(e).__name__)
            if cause != self._poll_err_said:
                self._poll_err_said = cause
                print(f"[telegram] getUpdates failed ({cause}): "
                      f"{str(e)[:200]}; retrying with backoff", flush=True)
            if code in (401, 404):
                raise RuntimeError(
                    f"Telegram refused the bot token (HTTP {code}): check the "
                    "token in stick.env") from None
            if code == 409 and self._conflicts > self.POLL_CONFLICT_GRACE:
                raise RuntimeError(
                    "another process is polling this bot token (HTTP 409 "
                    "Conflict): only one instance can run at a time") \
                    from None
            # reconnect with backoff; a dead channel must never stay dead
            await asyncio.sleep(min(5 * self._fails, 60))
            return []
        if self._poll_err_said:
            print("[telegram] getUpdates is answering again", flush=True)
        self._poll_err_said = ""
        self._conflicts = 0
        self._fails = 0
        self._last_poll_ok = time.time()   # a dump states the poll's age
        self._note_poll()

        out = []
        for u in updates:
            self._offset = max(self._offset, u["update_id"] + 1)
            iq = u.get("inline_query")
            if iq:
                # the picker is served to the allowlist only: an inline query
                # can arrive from any chat, even one the bot is not in, so a
                # stranger gets an empty list rather than his catalog (their
                # rule). No message is produced, so nothing reaches the agent.
                _frm = iq.get("from") or {}
                if _frm.get("id") in self.allowed:
                    try:
                        await self.answer_inline(iq.get("id") or "",
                                                 iq.get("query") or "",
                                                 int(iq.get("offset") or 0))
                    except (httpx.HTTPError, RuntimeError) as e:
                        print(f"[inline] {e}", flush=True)
                else:
                    self._note_stranger(_frm.get("id"))
                    try:
                        await self._post("answerInlineQuery",
                                         json={"inline_query_id":
                                               iq.get("id") or "",
                                               "results": [], "cache_time": 5})
                    except (httpx.HTTPError, RuntimeError):
                        pass
                continue
            cb = u.get("callback_query")
            if cb:
                frm = cb.get("from") or {}
                if frm.get("id") in self.allowed:
                    msg = cb.get("message") or {}
                    if frm.get("id") == self.owner_id:
                        self.chat_id = (msg.get("chat") or {}).get(
                            "id", self.chat_id)
                    out.append({"update_id": u["update_id"],
                                "callback_id": cb["id"],
                                "data": cb.get("data", ""),
                                "message_id": msg.get("message_id"),
                                "from_id": frm.get("id"),
                                "chat_id": (msg.get("chat") or {}).get("id"),
                                "chat_type": (msg.get("chat") or {}).get(
                                    "type", "private")})
                else:
                    # Hermes gates button taps on the callback allowlist and
                    # answers a refusal; a silent drop leaves the tapper's
                    # client spinning on the button forever. A stranger in
                    # silent mode has no buttons to tap and gets nothing.
                    if self.unknown == "pair":
                        await self.answer_callback(cb["id"],
                                                   "This bot is private.")
                continue
            # it being removed from a group is not a message, so nothing saw
            # it at all: the group-memory offer needs it (stick/groups)
            _mc = u.get("my_chat_member")
            if _mc:
                _chat = _mc.get("chat") or {}
                _new = (_mc.get("new_chat_member") or {}).get("status")
                _frm = _mc.get("from") or {}
                if _new in ("left", "kicked") \
                        and _frm.get("id") == self.owner_id:
                    out.append({"update_id": u["update_id"],
                                "event": "left_group",
                                "chat_id": _chat.get("id"),
                                "chat_title": _chat.get("title") or "",
                                "chat_type": _chat.get("type", "group"),
                                "from_id": _frm.get("id")})
                elif _new in ("member", "administrator") \
                        and _chat.get("type") in ("group", "supergroup"):
                    # it was ADDED somewhere: who did it matters, because
                    # that is the only evidence it has about whether he is
                    # in the group (solus/group-uninvited)
                    out.append({"update_id": u["update_id"],
                                "event": "joined_group",
                                "chat_id": _chat.get("id"),
                                "chat_title": _chat.get("title") or "",
                                "chat_type": _chat.get("type", "group"),
                                "from_id": _frm.get("id"),
                                "from_name": (_frm.get("first_name")
                                              or _frm.get("username") or "")})
                continue
            m = u.get("message") or u.get("edited_message")
            if not m:
                continue
            frm = m.get("from") or {}
            chat = m.get("chat") or {}
            chat_type = chat.get("type", "private")
            # AN ENABLED GROUP IS THE ONE PLACE A NON-ALLOWLISTED SENDER'S
            # MESSAGE IS NOT DROPPED: the group gate has to see it to refuse
            # it in one line (stick/groups). Everywhere else - private chats
            # and groups he has not enabled - an unknown sender is still
            # dropped before anything sees it.
            _enabled_group = False
            if chat_type in ("group", "supergroup") \
                    and getattr(self, "_store", None) is not None:
                try:
                    _g = self._store.group_get(int(chat.get("id")))
                    _enabled_group = bool(_g and _g.get("enabled"))
                except Exception:
                    _enabled_group = False
            if frm.get("id") not in self.allowed and not _enabled_group:
                self._note_stranger(frm.get("id"))
                await self._pair_greeting(m)
                continue
            # HIS DM TARGET NEVER MOVES TO A GROUP. This used to take the id
            # of whatever chat he wrote in, so the first message he sent in a
            # group of friends turned every later autonomous message, brief
            # and approval card into a group post (stick/groups).
            if frm.get("id") == self.owner_id and chat_type == "private":
                self.chat_id = chat.get("id", self.chat_id)
            if chat_type == "private" and frm.get("id") in self.allowed:
                # every allowed account keeps its own chat id, so a notice
                # can reach each of them (main 12-16)
                self.remember_chat(frm.get("id"), chat.get("id"))
            if self._store and self.chat_id is not None \
                    and chat_type == "private" \
                    and frm.get("id") == self.owner_id:
                self._store.kv_set("tg_chat_id", str(self.chat_id))
            if chat_type in ("group", "supergroup"):
                self._group_log(chat, frm,
                                m.get("text") or m.get("caption") or "",
                                m.get("message_id"), when=m.get("date"))
                if frm.get("id") == self.owner_id and self._store is not None:
                    # HIS OWN LINE IS PROOF HE IS IN THE GROUP, recorded here
                    # so the gate knows it even when the message itself is
                    # only chatter and never reaches the agent
                    try:
                        if self._store.group_get(int(chat.get("id"))) is None:
                            self._store.group_upsert(
                                int(chat.get("id")),
                                title=chat.get("title") or "", enabled=False)
                        self._store.group_owner_here(int(chat.get("id")))
                    except Exception:      # noqa: BLE001
                        pass
            text = m.get("text") or ""
            mentioned = False
            # THE MESSAGE HE REPLIED TO (main 12-16): its id and whether it is
            # ours. A reply to one of its own lines is how he asks why it said
            # that, and without the id there is nothing to look up.
            _rtm = m.get("reply_to_message") or {}
            replied_to_bot = bool((_rtm.get("from") or {}).get("is_bot"))
            # groups: answer only when mentioned or replied to
            if chat_type in ("group", "supergroup"):
                mention = f"@{self.bot_username}" if self.bot_username else ""
                if not mentioned and not replied_to_bot and m.get("voice") \
                        and getattr(self, "_store", None) is not None:
                    # A VOICE NOTE HAS NO TEXT TO CARRY A MENTION. In a group
                    # that is his and enabled, a note from someone who may
                    # trigger it is addressed to it (solus/group-voice);
                    # anywhere else it stays as silent as the rest.
                    try:
                        from . import groups as _grp
                        if _grp.may_answer_voice(
                                self._store, chat.get("id"), frm.get("id"),
                                self.owner_id):
                            mentioned = True
                    except Exception:      # noqa: BLE001
                        pass
                if mention and mention in text:
                    mentioned = True
                    text = text.replace(mention, "").strip()
                elif not replied_to_bot and not mentioned:
                    # observe mode: unmentioned group chatter goes to the
                    # rolling buffer, never to the agent and never to disk.
                    # HIS OWN line is the exception: it is how the gate
                    # learns the group is his (solus/group-uninvited), and
                    # the gate still answers only what is addressed.
                    if text and chat.get("id") is not None:
                        self._group_buf_note(chat["id"], frm, text)
                    continue
            item = {"update_id": u["update_id"],
                    "text": text, "message_id": m["message_id"],
                    "edited": "edited_message" in u,
                    "chat_id": chat.get("id"),
                    "chat_title": chat.get("title") or "",
                    "chat_type": chat_type,
                    "from_id": frm.get("id"),
                    "from_name": (frm.get("first_name")
                                  or frm.get("username") or ""),
                    "mentioned": mentioned,
                    "reply_to_bot": replied_to_bot,
                    "reply_to_mid": _rtm.get("message_id"),
                    "reply_to_from_bot": replied_to_bot}
            if m.get("message_thread_id"):
                item["thread_id"] = m["message_thread_id"]
            _fwd = forward_origin(m, self.owner_id)
            if _fwd is not None:
                # SOMEONE ELSE'S WORDS (row 116, 12-19): kept apart from his,
                # and the text every parser downstream reads opens with the
                # line that says so, so no command, approval or stop word in
                # a forward is ever read as his. The turn wraps the words as
                # data (tools.forward_block); see tools.FORWARD_KINDS.
                item["forwarded_from"] = _fwd
                item["forwarded_kind"] = "voice note" if m.get("voice") \
                    else "message"
            if chat_type in ("group", "supergroup"):
                ctx = self._group_buf_drain(chat.get("id"))
                if ctx:
                    item["group_context"] = ctx
            if m.get("media_group_id"):
                item["media_group_id"] = m["media_group_id"]
            if m.get("photo"):
                item["photo_file_id"] = m["photo"][-1]["file_id"]
                item["text"] = m.get("caption") or vision.BARE_PHOTO_ASK
            if m.get("voice"):
                item["voice_file_id"] = m["voice"]["file_id"]
                # duration and mime travel with the note: the size/duration
                # caps are checked before anything is uploaded (asr.py)
                item["voice_duration"] = int(m["voice"].get("duration") or 0)
                item["voice_mime"] = m["voice"].get("mime_type") or "audio/ogg"
            if m.get("document"):
                doc = m["document"]
                _name = doc.get("file_name", "file")
                _mime = (doc.get("mime_type") or "").lower()
                _size = int(doc.get("file_size") or 0)
                # A SCREENSHOT SENT AS A FILE IS A PICTURE (12-16). "Send
                # without compression" is the only way to send a crisp
                # screenshot, and every one of those arrived as a document,
                # went to docread, and came back "unsupported file type" -
                # the image itself never reached the model. The mime type
                # and the name decide the lane; the bytes decide whether it
                # can be read (vision.read).
                if _mime.startswith("image/") or (
                        vision.name_kind(_name) in vision.KNOWN):
                    item["photo_file_id"] = doc["file_id"]
                    item["photo_name"] = _name
                    item["text"] = (m.get("caption")
                                    or vision.BARE_PHOTO_ASK)
                    if _size > 20 * 1024 * 1024:
                        # the Bot API hands bots nothing over 20 MB: say the
                        # real reason instead of a failed download
                        item["photo_too_big"] = _size
                else:
                    item["document_file_id"] = doc["file_id"]
                    item["document_name"] = _name
                    item["text"] = m.get("caption") or ""
            if "forwarded_from" in item:
                _raw = m.get("text") or m.get("caption") or ""
                item["forwarded_text"] = _raw
                if _raw:
                    from .tools import forward_line as _fline
                    item["text"] = (_fline(item["forwarded_from"],
                                           item["forwarded_kind"])
                                    + "\n" + _raw)
            out.append(item)
        return out

    def commit_offset(self) -> None:
        """Save how far this client has been carried, once the batch it
        returned has actually been handled.

        It used to be saved inside poll(), so a crash while handling a
        message left the offset already past it and the provider would
        never send it again: the ask was lost, not redelivered (main
        12-16). The agent calls this after routing the batch, and a crash
        before it means the whole batch comes back."""
        if self._store:
            try:
                self._store.kv_set("tg_offset", str(self._offset))
            except Exception:  # noqa: BLE001 - never break a poll on this
                pass

    def rollback_offset(self) -> None:
        """Forget an advance the handler never got through.

        poll() moves the in-memory offset as it reads the batch; if
        handling that batch died, the next successful commit would skip
        the messages it never answered. The supervisor calls this on a
        death, so the batch comes back (main 12-16)."""
        if not self._store:
            return
        try:
            self._offset = int(self._store.kv_get("tg_offset", "0") or 0)
        except (TypeError, ValueError, Exception):  # noqa: BLE001
            pass

    def _obligation_open(self, method: str, kwargs: dict) -> int | None:
        """The pending row for a send that is about to happen, or None.

        Kind is the transport call, and the summary is what a person would
        call the thing: the first line of the words, or the file's name."""
        if not self._store:
            return None
        if getattr(self, "_last_obligation", None):
            # the same send, trying again (a plain fallback after a markup
            # rejection, a retry): one row for one send, not one per attempt
            self._open_obligation = self._last_obligation
            return self._last_obligation
        try:
            payload = kwargs.get("json") or {}
            data = kwargs.get("data") or {}
            words = str(payload.get("text") or payload.get("caption")
                        or kwargs.get("text") or data.get("caption") or "")
            name = ""
            files = kwargs.get("files") or {}
            for key in ("document", "photo", "voice", "audio", "video"):
                val = files.get(key, data.get(key))
                if isinstance(val, (tuple, list)) and val:
                    val = val[0]
                if isinstance(val, (str, os.PathLike)) and str(val):
                    name = os.path.basename(str(val))
                    break
            summary = (words.strip().split("\n")[0][:120] or name
                       or "(" + str(method) + ")")
            kind = {"sendMessage": "text", "sendDocument": "document",
                    "sendPhoto": "photo", "sendVoice": "voice",
                    "sendAudio": "voice", "sendVideo": "video"}.get(
                        str(method), str(method))
            did = self._store.delivery_add("telegram", kind, summary)
            self._open_obligation = did
            return did
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[send] obligation row not written: {e}", flush=True)
            self._open_obligation = None
            return None

    def _obligation_settled(self, did) -> None:
        """The send landed: the row says so, and no caller needs it.

        The id is kept until this send ends, because a send in pieces has
        something to say about the piece that landed: without it the caller
        writes a SECOND row for words the ledger already has as sent (main
        12-17: one landed chunk, two 'sent' rows)."""
        self._open_obligation = None
        self._last_obligation = None
        if not did or not self._store:
            return
        try:
            self._store.delivery_sent(did)
            self._settled_obligation = did
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[send] obligation row not settled: {e}", flush=True)

    def _take_settled_obligation(self) -> int | None:
        """The row of the part that just landed, once.

        The adopt-don't-duplicate rule, for the other side of a failure: a
        caller that reports what DID reach him reuses this row instead of
        writing a second one for the same words."""
        did = getattr(self, "_settled_obligation", None)
        self._settled_obligation = None
        return did

    def _obligation_failed(self, did, error: str = "") -> None:
        """The send did not go: the row stays pending for the caller that
        queues or doubts it, and that caller adopts it rather than writing a
        second row for the same words.

        The kind of failure and the wait the platform asked for are written
        here, on the first failure, not only on a retry: a flood refusal that
        was never retried used to leave a row with no kind at all, so a
        restart could not tell it was still inside the penalty."""
        if not did:
            return
        self._last_obligation = did
        if not self._store:
            return
        try:
            kind, wait = classify_send_error(str(error or ""))
            self._store.delivery_attempt(did, str(error or ""), None,
                                         kind=kind, wait=wait)
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[send] obligation kind not written: {e}", flush=True)

    def _take_obligation(self) -> int | None:
        """The pending row of the send that just failed, once."""
        did = getattr(self, "_last_obligation", None)
        self._last_obligation = None
        self._open_obligation = None
        return did

    async def _post_quiet(self, method: str, exactly_once: bool = False,
                          obligation: bool = True, **kwargs):
        """Sends retry transient failures with backoff, then log and return
        None: a lost message must never raise into the handler that already
        did the work (a false 'something broke' is worse than silence).
        A markup parse rejection is final: retrying the same text can never
        succeed, so fail fast and let the caller fall back to plain."""
        # a target already known dead gets exactly one attempt: spending the
        # full retry budget to learn what the mark already says is the defect
        # the mark exists to prevent (measured: nine calls to settle, six
        # more to ignore the answer) (12-16)
        tries = 1 if self.target_dead() else 3
        # THE ROW EXISTS BEFORE THE SEND (main 12-17). Every other row in the
        # ledger was written after a failure, so a crash between "the answer
        # is ready" and the platform's ACK left nothing at all: the words were
        # gone and nothing said so. This is the obligation row, open in
        # 'pending' while the send is in flight and settled either way. It is
        # best-effort like the rest of the ledger: if it cannot be written the
        # send still goes, and the trace says the row was not written.
        # ONE ROW PER MESSAGE, NOT PER PIECE (main 12-17). A long reply is
        # sent as several calls, and the ledger's unit is the message he was
        # told: a row per chunk turned one reply into three rows and broke
        # the record of "what landed, what is still owed". A single-piece
        # send - almost all of them - opens its row here, before the attempt.
        _did = self._obligation_open(method, kwargs) if obligation else None
        self._last_never_left = False
        delay = 1.0
        for attempt in range(tries):
            try:
                res = await self._post(method, **kwargs)
                self._last_error = ""
                self._last_ambiguous = False
                self._obligation_settled(_did)
                return res
            except Exception as e:
                self._last_error = f"{type(e).__name__}: {str(e)[:200]}"
                self._last_ambiguous = may_have_landed(self._last_error)
                if getattr(self, "_last_never_left", False):
                    # the client proved the request was never written, which
                    # outranks a string nobody recognises
                    self._last_ambiguous = False
                if "can't parse" in str(e).lower():
                    print(f"[send] {method} markup rejected: {e}", flush=True)
                    self._last_ambiguous = False   # nothing was ever sent
                    return None
                if exactly_once and self._last_ambiguous:
                    # IT MAY HAVE LANDED (12-17): a second attempt here is the
                    # same words to a real person twice, which is worse than a
                    # delay. Stop at the first attempt that is in doubt and let
                    # the caller record the doubt instead of retrying it.
                    print(f"[send] {method} unconfirmed after "
                          f"{attempt + 1} attempt(s): {e}", flush=True)
                    # the doubtful send keeps its own row too: the caller
                    # records the doubt against it instead of writing a
                    # second row for the same words
                    self._obligation_failed(_did, self._last_error)
                    return None
                if attempt == tries - 1:
                    print(f"[send] {method} failed after retries: {e}",
                          flush=True)
                    self._obligation_failed(_did, self._last_error)
                    return None
                if self._last_ambiguous:
                    # A REDELIVERY THAT MIGHT DUPLICATE CARRIES THE MARK (main
                    # 12-17). The exactly_once callers stop at the doubt and
                    # record it as unconfirmed, which is the stricter path and
                    # stays as it is. These others do repeat - a notice, a
                    # lead-in, a queued item's own piece - so the repeat says
                    # what it is, to him and on the row, instead of arriving as
                    # a second copy that reads like a new message.
                    kwargs = self._marked_for_repeat(kwargs)
                    self._doubt_on_row(_did, self._last_error,
                                       attempt=attempt + 1)
                await asyncio.sleep(delay)
                delay *= 2

    def begin_turn(self) -> None:
        """A turn starts: what it sends is counted from here.

        The merge rule needs to know whether the message it would join was sent
        in THIS turn, and the delivery net needs to know whether this turn sent
        anything at all."""
        self._turn += 1
        self.sent_this_turn = 0
        self.merged_this_turn = 0

    def _mergeable(self, text: str, reply_to=None, chat=None) -> bool:
        """Whether this text is a FRAGMENT that belongs on the message before it.

        A merge is for a one-line follow-up, and it must be impossible for it to
        swallow a complete reply. Live 12-17: a 143-character answer that opened
        "That reminder change did not go through - your reminders are unchanged"
        was appended to an older message, send() returned that old id, no new
        message was sent, and the turn ended in silence with the answer sitting
        in a message he had already read.

        So the rule is structural, not a list of sentences: short (MERGE_MAX),
        one line, and the message it joins was sent in this same turn."""
        t = str(text or "").strip()
        if not t or len(t) > MERGE_MAX or "\n" in t:
            return False
        if reply_to is None or reply_to != self._last_reply_to:
            return False
        # the same chat, not just the same message: two audiences never share a
        # bubble, and a merge that crossed chats left one of them silent
        return chat is not None and chat == self._last_chat

    async def send(self, text: str, reply_to: int | None = None,
                   buttons: list | None = None,
                   chat_id: int | None = None) -> int | None:
        """Send text; returns message_id of the last chunk. buttons: one row of
        (label, callback_data) tuples rendered as an inline keyboard."""
        # a reply to a group turn goes to that group; everything else goes
        # to his own chat (chat_id is None there)
        target = int(chat_id) if chat_id else self.chat_id
        if target is None:
            return None
        # the inbound message this text answers, kept before the payload code
        # clears reply_to: it is what tells a follow-up from a new answer
        _answered = reply_to
        # a new send starts with no doubt carried over from the last one, and
        # no row of an earlier send to adopt
        self._last_ambiguous = False
        self._settled_obligation = None
        if chat_id is None and not buttons:
            # a send that may have landed is never repeated, so the only way
            # he can learn about it is here: the first send that works
            try:
                await self._report_unconfirmed()
            except Exception:          # noqa: BLE001 - never block a reply
                pass
        text = strip_placeholders(text.replace("\x00", ""))   # NUL: rejected
        if not buttons:
            # one choke point: every string that leaves for him passes
            # these rules here, so a new path cannot bypass them (live
            # 12-10: the pronoun rule held on the delivery path while the
            # status path sent "that, researching")
            merged = (f"{getattr(self, '_last_text', '')}\n\n"
                      f"{outgoing_text(text)}").strip()
            # A MERGE THAT DOES NOT FIT IS NOT A MERGE (12-19): this was cut
            # to 4000, so the follow-up's own end was dropped from an edit
            # that "landed". Too long to join, it goes as its own message.
            if (_points_back(text) and getattr(self, "_last_mid", None)
                    and self._mergeable(text, _answered, target)
                    and utf16(merged) <= 4000):
                # a message that opens by pointing at an earlier one only
                # means anything next to it: append it to the message
                # already sent rather than sending a fragment alone
                landed = False
                try:
                    landed = await self.edit_message(self._last_mid, merged)
                except Exception as e:      # noqa: BLE001 - never block a send
                    self._last_error = f"{type(e).__name__}: {str(e)[:200]}"
                    landed = False
                if landed:
                    self._last_text = merged
                    self.merged_this_turn += 1
                    print("[telegram] merged backwards-pointing message",
                          flush=True)
                    return self._last_mid
                # THE MERGE THAT NEVER LANDED IS NOT A MERGE (main 12-17).
                # edit_message used to swallow its own failure, so send()
                # could not tell a merge from a lost line: it returned the old
                # id, counted a merge, and no message was sent at all.
                if self._last_ambiguous:
                    # it may be on screen already: sending the fragment again
                    # is the same words to a real person twice. edit_message
                    # has recorded the doubt and the next send that works says
                    # it, which is the rule every other send follows.
                    return self._last_mid
                print("[telegram] merge did not land, sending it alone: "
                      f"{self._last_error}", flush=True)
            text = outgoing_text(text)
        # S8: a registered secret (provider key, planted credential) never
        # reaches the chat, even on the raw command path
        text = redact_literals(text)
        print(f"[telegram] send chars={len(text)} reply_to={reply_to}",
              flush=True)
        if not buttons and not any(c.isalnum() or c == "?" for c in text):
            return None     # emoji/punctuation-only text is never a reply
        if buttons:
            # Approvals and any buttoned prompt are sent raw (no HTML, no
            # marker stripping): a command like rm -rf *.log *.tmp must
            # never be rendered or altered.
            # Buttons ride on the LAST chunk only, so nobody taps before
            # reading the whole message.
            last_id = None
            markup = {"inline_keyboard": [[
                {"text": label, "callback_data": data}
                for label, data in buttons]]}
            # raw: no markdown stripping either, so backticks, __x__, ** and
            # a leading # reach the owner exactly as they will run
            chunks = _split(text)
            # ONE ROW FOR THE CARD, OPENED BEFORE ITS FIRST PIECE (main 12-17).
            # This branch split with _split and left obligation at its default,
            # so every chunk opened its own row: the same defect the text path
            # was just fixed for, one branch over. A card is usually one piece,
            # which is why it went unnoticed - the shape, not the frequency, is
            # what matters.
            _mrow = self._obligation_open("sendMessage",
                                          {"json": {"text": text}})
            _landed = None          # the last piece that did reach him
            _failed_at = None       # the piece a definite failure stopped at
            for k, chunk in enumerate(chunks):
                payload = self._threaded(
                    {"chat_id": target, "text": chunk})
                if k == len(chunks) - 1:
                    payload["reply_markup"] = markup
                if reply_to:
                    payload["reply_to_message_id"] = reply_to
                res = await self._post_quiet("sendMessage",
                                             exactly_once=True,
                                             obligation=False, json=payload)
                if res is None and self._last_ambiguous:
                    # a card may have landed: recorded, and the rest of it is
                    # not sent on top of a copy that may already be there
                    self._obligation_failed(_mrow, self._last_error)
                    self._note_unconfirmed(text, self._last_error)
                    return _landed
                if res is None:
                    # A PIECE THAT PROVABLY DID NOT GO IS NEVER DROPPED (main
                    # 12-17): this loop used to send the pieces after it and
                    # throw this one away, so a split card lost a line with no
                    # row, no queue and nothing said. The rest is owed from
                    # here, and sending a later piece over the gap would put
                    # the card back out of order.
                    _failed_at = k
                    last_id = None
                    break
                last_id = res.get("message_id") if res else None
                if last_id:
                    _landed = last_id
                reply_to = None
            if last_id is not None:
                self._obligation_settled(_mrow)
                return last_id
            if _landed:
                # part of the card went, so the whole of it is not owed: what
                # landed is this row, and the tail is the rest
                _tail = "\n".join(chunks[_failed_at or 0:])
                self._obligation_settled(_mrow)
                if _tail.strip():
                    self._queue(_tail)
                self._outbox_note = True
                return _landed
            # nothing of it went: the words are kept, not swallowed, and the
            # card's own row is the row the failure is recorded against
            _kept = None
            if text.strip():
                self._obligation_failed(_mrow, self._last_error)
                _kept = self._queue(text)
            self._maybe_mark_dead(self._last_error)
            _kind, _ = classify_send_error(self._last_error)
            if _kept is not None and _kind == "dead":
                if _kept in self._outbox:
                    self._outbox.remove(_kept)
                self._save_outbox()
                await self._mark_dead(
                    _kept, why=f"dead target: {self._last_error}"[:200])
            self._outbox_note = True
            return None
        last_id = None
        _landed = None          # the last chunk that did reach him
        _failed_at = None       # the chunk a definite failure stopped at
        _unconfirmed = False    # already recorded in the ledger, once
        # Split the scrubbed source once (fence-aware, length-capped), then
        # render each chunk: HTML entities can never straddle a message
        # boundary and every chunk fits Telegram's cap.
        sources, overflow = _burst(text)
        pairs = [(_md_to_html(src), _plain(src)) for src in sources]
        _last_src = ""          # the source of the piece last_id names
        # ONE ROW FOR THE MESSAGE, OPENED BEFORE THE FIRST PIECE (main 12-17).
        # A long reply is several transport calls, and the record of a send
        # has to exist before the send: for the whole message, not only for
        # the pieces after the first. The row is settled when the message is
        # out, and it is the row the tail and the doubt are recorded against.
        _mrow = self._obligation_open("sendMessage", {"json": {"text": text}})
        for _ci, (chunk, plain_text) in enumerate(pairs):
            payload = self._threaded({"chat_id": target, "text": chunk,
                       "parse_mode": "HTML"})
            if reply_to:
                payload["reply_to_message_id"] = reply_to
            res = await self._post_quiet("sendMessage", exactly_once=True,
                                        obligation=False, json=payload)
            if res is None and self._last_ambiguous:
                # IT MAY HAVE LANDED (12-17): neither the plain fallback nor
                # the rest of the message is attempted, and nothing is queued
                self._obligation_failed(_mrow, self._last_error)
                self._note_unconfirmed(text, self._last_error)
                _unconfirmed = True
                break
            if res is None:
                # Markup rejected or the send failed: never lose the words.
                plain = self._threaded(
                    {"chat_id": target, "text": plain_text[:4000]})
                if reply_to:
                    plain["reply_to_message_id"] = reply_to
                res = await self._post_quiet("sendMessage",
                                            exactly_once=True,
                                            obligation=False, json=plain)
                if res is None and self._last_ambiguous:
                    self._obligation_failed(_mrow, self._last_error)
                    self._note_unconfirmed(text, self._last_error)
                    _unconfirmed = True
                    break
                if res is None:
                    # A FAILURE THAT PROVES NOTHING LEFT (12-17). The pieces
                    # after this one are not attempted: what is owed is the
                    # tail from HERE, and sending a later piece before the
                    # queue decides would put the message back out of order.
                    _failed_at = _ci
                    last_id = None
                    break
            last_id = res.get("message_id") if res else None
            if last_id:
                _landed = last_id
                _last_src = sources[_ci]
            reply_to = None
        if last_id:
            # the next backwards-pointing message is appended to this one.
            # THE WORDS OF THAT PIECE, NOT OF THE REPLY (12-19): last_id is
            # the last piece sent, and keeping the whole reply cut to 4000
            # kept the FIRST piece's words, so a follow-up after a two-piece
            # reply rewrote the second message with the first one's text.
            self._last_mid = last_id
            self._last_text = _last_src
            # a real message reached him, in this turn: the only thing that
            # counts as one (a merge above does not reach this line)
            self._last_turn = self._turn
            self.sent_this_turn += 1
            self._last_reply_to = _answered
            self._last_chat = target
        if last_id is not None:
            # the whole message is out
            self._obligation_settled(_mrow)
        if overflow:
            # past the burst cap the answer is not truncated: the rest is
            # sent as the follow-up it is (12-16)
            for part in overflow:
                self._queue(part)
        if last_id is None:
            if self._last_ambiguous:
                # IT MAY HAVE LANDED (12-17). Never queued and never retried:
                # a duplicate to a real person is worse than a delay, so the
                # words are recorded as unconfirmed in the ledger and left
                # alone. Whatever did reach him is returned as its id, so a
                # caller that only asks "did anything go" does not deliver the
                # whole message again.
                if not _unconfirmed:
                    self._obligation_failed(_mrow, self._last_error)
                    self._note_unconfirmed(text, self._last_error)
                return _landed
            if _landed:
                # PART OF IT WENT, SO THE WHOLE OF IT IS NOT OWED (12-17):
                # queueing the text here sent the pieces that had landed to
                # him a second time. The tail is queued, and the ledger says
                # both halves - a sent row for what reached him and a pending
                # row for the rest - so nothing later decides the first piece
                # was never said.
                _tail = "\n\n".join(p[1] for p in pairs[_failed_at or 0:])
                # what landed is this message's own row, settled: a second
                # row for the same piece was the duplicate this replaces
                self._obligation_settled(_mrow)
                if _tail.strip():
                    self._queue(_tail)
                self._outbox_note = True
                print(f"[send] kept the tail for a later retry: "
                      f"{len(_tail)} of {len(text)} chars", flush=True)
                return _landed
            # every attempt failed: the words are kept, not swallowed, and
            # they go out with a line saying so as soon as a send works
            _kept = None
            if text.strip():
                # the message's own row is the row this failure is recorded
                # against, not a second one, and it carries the reason: the
                # classifier runs here for a one-piece message whose only
                # transport call never opened a row of its own
                self._obligation_failed(_mrow, self._last_error)
                _kept = self._queue(text)
            # a permanent failure marks the target here, at the send he
            # asked for, so the next attempt is one call and not a budget
            self._maybe_mark_dead(self._last_error)
            # AND THE MESSAGE'S OWN ROW SAYS SO NOW (row 12). This message is
            # not waiting for anything: the address refused it. Left pending
            # until a flush got round to it, /deliveries showed "pending"
            # under a head line saying the chat was dead, and the two
            # disagreed about the same message.
            _kind, _ = classify_send_error(self._last_error)
            if _kept is not None and _kind == "dead":
                if _kept in self._outbox:
                    self._outbox.remove(_kept)
                self._save_outbox()
                await self._mark_dead(
                    _kept, why=f"dead target: {self._last_error}"[:200])
            self._outbox_note = True
            print(f"[send] kept for a later retry: {len(text)} chars",
                  flush=True)
        else:
            await self._flush_outbox()
        if last_id:
            # a send that works proves the target is reachable again, so the
            # mark goes: one block must never make him unreachable (12-16)
            self._clear_dead_target()
        return last_id

    async def leave_chat(self, chat_id: int) -> bool:
        """Leave a group by his word. A failure is reported, never hidden."""
        res = await self._post("leaveChat", json={"chat_id": int(chat_id)})
        return bool(res)

    async def send_to(self, chat_id: int, text: str):
        """Send words to a chat that is not his own (another person).

        Nothing is rewritten on this path: no HTML, no marker stripping, no
        merge into the last reply. He approved those words, so those are the
        words that leave. A failure raises: the caller has to tell him why.

        WHAT COMES BACK IS A FACT, NOT AN ID OR A SHRUG (#289): the platform
        answers with a message_id when it accepted the message and with
        nothing when its response carries none, and those are two different
        things - "sent, and here is the id that proves it" and "accepted, and
        I cannot confirm it". A caller given one value for both read the
        second as the first and told him a message had gone. `Sent` carries
        both facts, and the sentence and the ledger row are written from it.
        """
        if not str(text or "").strip():
            raise RuntimeError("nothing to send")
        last = None
        chunks = _cap_chunks(_split(str(text)))[0]
        # THE ROW EXISTS BEFORE THE FIRST PIECE, HERE TOO (main 12-17). This
        # path sent words to another person with no delivery row at all: the
        # outbound ledger is written by the caller after the fact, so a crash
        # between his tap and that write left nothing, and the person on the
        # other end has no way to know either. One row for the whole message,
        # not one per chunk.
        self._last_obligation = None      # a new message, not a retry
        _mrow = self._obligation_open("sendMessage",
                                      {"json": {"text": str(text)}})
        try:
            for chunk in chunks:
                res = await self._post("sendMessage",
                                       json={"chat_id": int(chat_id),
                                             "text": chunk})
                last = res.get("message_id") if res else None
        except Exception as e:
            # WHAT THE TRANSPORT SAID IS THE ROW'S FACT, and the raise still
            # goes to the caller, which is what tells him why. The row is not
            # left pending: nothing retries this send, and a pending row under
            # a "failed" outbound line is the two records disagreeing about
            # the same message.
            err = f"{type(e).__name__}: {str(e)[:200]}"
            if _mrow and self._store:
                try:
                    kind, wait = classify_send_error(err)
                    why = ("send_to: " + err
                           + (" (part of it had already gone)"
                              if last else ""))[:300]
                    self._store.delivery_attempt(_mrow, err, None,
                                                 kind=kind, wait=wait)
                    self._store.delivery_dead(_mrow, why)
                    if may_have_landed(err):
                        # it may be at the other end already: a resend that
                        # cannot see that is the duplicate this area exists
                        # to prevent. The same sentence, so the mark does not
                        # overwrite what the row already said.
                        self._store.delivery_dup_risk(_mrow, err, attempt=1)
                except Exception as le:  # noqa: BLE001 - the raise wins
                    print(f"[send] send_to row not settled: {le}",
                          flush=True)
            self._last_obligation = None
            self._open_obligation = None
            raise
        self._obligation_settled(_mrow)
        from .outbound import Sent
        return Sent("sent", str(last)) if last not in (None, "") \
            else Sent("accepted", "")
    def undelivered(self) -> int:
        """How many messages are waiting to be sent again."""
        return len(self._outbox)

    def _sweep_in_flight(self) -> None:
        """A row still 'pending' at boot, and not in the outbox, is a send
        that was in flight when the box stopped.

        THE OBLIGATION ROW'S ONE CASE HAD NO READER (main 12-17). The row is
        opened before the send exactly so that a crash between "the answer is
        ready" and the platform's ACK leaves a record - and nothing at boot
        ever looked at a pending row. It stayed pending for ever: the ledger
        said a line was owed, nothing ever said so, and nothing would ever
        close it. That is the same doubt as a send that may have landed, so it
        is recorded as that: unconfirmed, never resent, and said once on the
        next send that works.

        A pending row whose id is in the outbox is NOT this: the queue still
        owes it and the flush will settle it, so it is left alone."""
        if not self._store:
            return
        queued = {it.get("id") for it in self._outbox if it.get("id")}
        try:
            rows = self._store.delivery_rows("pending", limit=500)
        except Exception:          # noqa: BLE001 - never block a boot
            return
        for r in rows:
            if r.get("id") in queued:
                continue
            try:
                self._store.delivery_unconfirmed(
                    r["id"], "in flight when the box stopped")
            except Exception:      # noqa: BLE001
                continue
            print(f"[send] a send was in flight when the box stopped: "
                  f"{r.get('summary')!r}", flush=True)

    def _load_untold_doubts(self) -> None:
        """Doubt rows nobody has been told about, into the list that says them.

        Read from the store, not remembered: 'said once' has to mean once
        across restarts. A row leaves this list by being told (told_at), not by
        the process ending.

        ONE SENTENCE FOR THE WHOLE LOAD, AND NONE FOR THE OLD ONES (main 12-17).
        An older store gains the column as NULL, so the first start after this
        deploys can find a dozen doubts at once - and a sweep is not a person,
        so it does not speak per row. They are said together, once, by the next
        send that works, and the sentence names how many.

        A doubt from past the sendable window is not a doubt any more: the
        sentence offers to repeat a message he asked about minutes ago, and a
        weeks-old one is a gap, which already has a line of its own - the
        recovery announcement counts stale rows. So those are turned stale and
        marked told here, and the gap line carries them."""
        if not self._store:
            return
        try:
            rows = self._store.delivery_untold()
        except Exception:          # noqa: BLE001 - never block a boot
            return
        cutoff = time.time() - OUTBOX_STALE
        fresh = []
        for r in rows:
            if float(r.get("ts") or 0.0) < cutoff:
                try:
                    self._store.delivery_stale(
                        r["id"], "an old doubt: the gap line counts it")
                    self._store.delivery_told(r["id"])
                except Exception:      # noqa: BLE001
                    pass
                continue
            fresh.append(r)
        for r in fresh:
            self._unconfirmed.append({
                "text": str(r.get("summary") or "")[:60],
                "why": str(r.get("error") or "")[:200],
                "id": r["id"], "ts": float(r.get("ts") or 0.0),
                "told": False})
        if rows:
            print(f"[send] {len(fresh)} doubt(s) from before this start, "
                  f"{len(rows) - len(fresh)} too old and counted as a gap; "
                  "said once on the next send that works", flush=True)

    def _sweep_stale(self) -> None:
        """Abandon the stale rows that are never coming back.

        A stale row is recoverable, not dead: it is the ledger's memory of an
        answer he never got, and the boot sweep is the only thing that may
        turn one into an abandonment, because only a boot knows how long the
        channel was gone (12-16)."""
        if not self._store:
            return
        cutoff = time.time() - OUTBOX_ABANDON
        try:
            rows = self._store.delivery_rows("stale", limit=500)
        except Exception:          # noqa: BLE001 - never block a boot
            return
        for r in rows:
            try:
                if float(r.get("ts") or 0) < cutoff:
                    self._store.delivery_dead(
                        r["id"], "abandoned at boot: stale past "
                                 f"{int(OUTBOX_ABANDON // 86400)} days")
            except Exception:      # noqa: BLE001
                pass

    def _gap_ids(self) -> list:
        if not self._store:
            return []
        try:
            return [int(x) for x in json.loads(
                self._store.kv_get("tg_gap", "[]") or "[]")]
        except Exception:          # noqa: BLE001
            return []

    async def _announce_gap(self) -> bool:
        """One line on recovery, not one per message.

        After an outage he needs to know there is a gap and how big it is:
        silence is what makes him stop trusting the box, and a per-message
        notice cannot survive the outage that caused it (12-16)."""
        if not self._store:
            return True
        try:
            rows = self._store.delivery_rows("stale", limit=200)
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
        res = await self._post_quiet(
            "sendMessage", json=self._threaded(
                {"chat_id": self.chat_id, "text": line}))
        if res is None:
            return False           # said when the channel is really back
        try:
            self._store.kv_set("tg_gap", json.dumps(
                said + [r["id"] for r in fresh]))
        except Exception:          # noqa: BLE001
            pass
        return True

    def _deadlines_from_ledger(self) -> None:
        """Fill in a missing item deadline from its delivery row."""
        if not self._store:
            return
        for item in self._outbox:
            # a zero next_at is a real deadline - due now - and only a
            # missing one is what a lost queue leaves behind
            if "next_at" in item or not item.get("id"):
                continue
            try:
                row = self._store.db.execute(
                    "SELECT * FROM delivery WHERE id=?",
                    (int(item["id"]),)).fetchone()
            except Exception:      # noqa: BLE001 - never block a flush
                continue
            if not row:
                continue
            due = retry_deadline(dict(row))
            if due is None:
                # the row says never: a dead target is not retried by a timer
                continue
            item["next_at"] = due
            print(f"[send] deadline for {item['id']} from the ledger: "
                  f"{due:.0f}", flush=True)

    def _load_outbox(self) -> list:
        if not self._store:
            return []
        try:
            items = json.loads(self._store.kv_get(OUTBOX_KEY) or "[]")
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
        if not self._store:
            return
        try:
            self._store.kv_set(OUTBOX_KEY, json.dumps(self._outbox))
        except Exception:          # noqa: BLE001 - never lose a reply to this
            pass

    def _queue(self, item):
        """Keep one message or file for a later retry, bounded so a wedged
        send cannot grow the queue without end.

        Returns the item, because the caller that just failed needs the row id
        it carries to mark that row dead at the moment it failed (row 12)."""
        if isinstance(item, str):
            item = {"kind": "text", "text": item}
        item.setdefault("attempts", 0)
        item.setdefault("next_at", 0.0)
        item.setdefault("queued_at", time.time())
        if self._store and not item.get("id"):
            _open = self._take_obligation()
            if _open:
                item["id"] = _open
        if self._store and not item.get("id"):
            try:
                summary = (str(item.get("text") or "")
                           or str(item.get("name") or "")
                           or os.path.basename(str(item.get("path") or "")))
                item["id"] = self._store.delivery_add(
                    "telegram", item.get("kind", "text"),
                    summary.strip().split("\n")[0][:120] or "(file)")
            except Exception:      # noqa: BLE001 - the ledger never blocks a send
                pass
        self._outbox.append(item)
        if len(self._outbox) > OUTBOX_CAP:
            dropped = len(self._outbox) - OUTBOX_CAP
            lost = self._outbox[:dropped]
            self._outbox = self._outbox[dropped:]
            # A DROPPED LINE'S ROW STOPS BEING TRUE THE MOMENT IT IS DROPPED
            # (main 12-17). It stayed 'pending' - the record saying a line was
            # still owed by a queue that no longer had it - and the next boot
            # found it and called it a doubt, which is right and a restart too
            # late. Stale is the state the recovery line already counts, so the
            # line he is told about an outage now includes the lines the outage
            # pushed off the end.
            for it in lost:
                did = it.get("id")
                if not did or not self._store:
                    continue
                try:
                    self._store.delivery_stale(
                        did, "dropped: the outbox was full")
                except Exception:      # noqa: BLE001
                    pass
            print(f"[send] outbox full: dropped {dropped} oldest item(s)",
                  flush=True)
        self._save_outbox()
        return item

    #: what he is told when a send may have landed. Plain words, no ledger
    #: vocabulary, and it promises nothing that is not true: the words are not
    #: sent again, and he can ask for them.
    UNCONFIRMED_LINE = ("That message may not have gone through, and I'm not "
                        "sending it again in case it did. If you didn't get "
                        "it, ask me and I'll repeat it.")
    #: the same sentence for more than one, because a start can find a dozen
    #: at once and saying the singular a dozen times is a sweep talking (12-17)
    UNCONFIRMED_MANY = ("{n} messages may not have gone through, and I'm not "
                        "sending them again in case they did. If you didn't "
                        "get them, ask me and I'll repeat them.")

    #: what a redelivery says when the attempt before it may have landed. An
    #: attempt that provably did not leave is retried clean; one that may have
    #: landed is only ever repeated with this on it, so a second copy reads as
    #: a repeat and not as a new message (12-17).
    DUP_MARK = "(sent again - this may be a repeat)"

    def _doubt_on_row(self, did, error: str = "", attempt: int = 0) -> None:
        """The row says WHICH attempt may have landed, and what it said (12-17).

        The mark he reads is the marker line; this is the same fact in the
        record, so /deliveries never shows a repeat as a clean send and a
        reader can tell a timeout at the second attempt from a 500 at the
        first."""
        if not did or not self._store:
            return
        try:
            self._store.delivery_dup_risk(did, str(error or "")[:300],
                                          attempt=attempt)
        except Exception as e:          # noqa: BLE001 - never block a send
            print(f"[send] duplicate mark not written: {e}", flush=True)

    @classmethod
    def _marked_for_repeat(cls, kwargs: dict) -> dict:
        """The same send with the marker that says it may be a repeat.

        Only the words change, never the target, the files or the keyboard.
        A send that carries no words at all (a bare file) has nothing to put
        the mark in: it keeps its marked row, and that is the whole mark."""
        out = dict(kwargs)
        for holder in ("json", "data"):
            body = out.get(holder)
            if not isinstance(body, dict):
                continue
            body = dict(body)
            for key in ("text", "caption"):
                if str(body.get(key) or "").strip():
                    body[key] = f"{cls.DUP_MARK}\n{body[key]}"
                    out[holder] = body
                    return out
        return out

    async def _report_unconfirmed(self) -> None:
        """Say the one sentence, on the next send that works, and once.

        Not a retry: the words are never sent again, because a duplicate to a
        real person is worse than a delay. Not a timer either: during an
        outage a notice would fail on the same dead channel and produce a
        second silent failure. The next send that works is the first moment
        the channel is known to be back, so that is when the doubt is
        spoken (12-17)."""
        due = [u for u in self._unconfirmed if not u.get("told")]
        if not due or self.chat_id is None:
            return
        line = (self.UNCONFIRMED_LINE if len(due) == 1
                else self.UNCONFIRMED_MANY.format(n=len(due)))
        try:
            res = await self._post_quiet(
                "sendMessage", exactly_once=True,
                json=self._threaded({"chat_id": self.chat_id,
                                     "text": line}))
        except Exception:              # noqa: BLE001 - never block a reply
            return
        if res is None and not self._last_ambiguous:
            return                     # never offered: said when the channel is back
        if res is None:
            # THE SENTENCE ABOUT A DUPLICATE MUST NOT BECOME ONE (12-17). An
            # ambiguous failure means one of the attempts may have landed, so
            # the notice is in exactly the doubt it is reporting: it is marked
            # said anyway, because a second copy of the sentence is worse than
            # the doubt going unmentioned once. Same trade as the message.
            print("[telegram] the doubt was said, and may have been said "
                  "twice", flush=True)
        for u in due:
            u["told"] = True
            did = u.get("id")
            if did and self._store:
                try:
                    self._store.delivery_told(did)
                except Exception:      # noqa: BLE001 - never block a reply
                    pass
        print(f"[telegram] said the doubt about {len(due)} send(s)", flush=True)

    def _note_unconfirmed(self, text: str, why: str):
        """A send that is in doubt: recorded, never resent.

        The same state WhatsApp records (store.delivery_unconfirmed): it left
        and nothing said it landed, so it is neither sent nor known to have
        failed, and it is never retried automatically (12-17)."""
        first = str(text or "").strip().split("\n")[0][:60]
        # THE ROW THIS SEND ALREADY HAS, WHICHEVER STATE IT IS IN (#164): the
        # failed row first, and failing that the row of the part that landed,
        # so a doubt after a landed piece is recorded on the send's one row
        # rather than as a second row for words the ledger already holds
        did = self._take_obligation() or self._take_settled_obligation()
        if self._store:
            try:
                if not did:
                    did = self._store.delivery_add("telegram", "text", first)
                self._store.delivery_unconfirmed(did, str(why or "")[:300])
            except Exception:      # noqa: BLE001 - never block on the ledger
                did = None
        self._unconfirmed.append({"text": first, "why": str(why or "")[:200],
                                  "id": did, "ts": time.time(), "told": False})
        print(f"[telegram] unconfirmed, not resent: {first!r} ({why})",
              flush=True)
        return did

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

        Each item retries with backoff and is marked dead after
        OUTBOX_TRIES: a target that never answers gets one plain line, not
        a loop (12-16)."""
        if self._flushing or self.chat_id is None:
            return
        if self.target_dead():
            # an automatic flush never retries a marked target; what is
            # queued is recorded as dead with the reason, because it will
            # never go out and a pending row would be a lie (12-16)
            for item in list(self._outbox):
                if item.get("notice"):
                    continue
                self._outbox.remove(item)
                await self._mark_dead(
                    item, why="dead target: the address does not accept "
                              "messages")
            self._save_outbox()
            return
        # A RESTART CAN LOSE THE QUEUE'S OWN DEADLINE, NOT THE LEDGER'S
        # (main 12-17): an item that came back without next_at asks its row
        # when it is due, and a row that says "flood, 600s from the last
        # attempt" is not sent early just because the JSON lost the number.
        self._deadlines_from_ledger()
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
            # THE LEAD-IN IS NOT A SEND OF ITS OWN (12-18). It used to go out
            # as its own message before the queued one, so a channel that
            # refused the message left him with "One message didn't get
            # through earlier. Here it is:" and nothing behind it - a promise
            # with no message, which is worse than the silence it replaced.
            # The flag is set again on the next pass, so the promise repeated
            # once per attempt. It now rides in the same send as the message it
            # introduces: either both arrive or neither does.
            for item in list(due):
                if item not in self._outbox:
                    continue
                mine = self._age_of(item)
                if (not item.get("notice")
                        and (mine is None or mine > OUTBOX_LATE)):
                    # THE LATE NOTE RIDES WITH THE MESSAGE TOO (12-18). Sent on
                    # its own it announced a message that the next pass could
                    # then drop as too old: "This was ready 9 minutes ago, so
                    # it may be out of date." with nothing after it.
                    item["_late_note"] = self._late_line(mine)
                ok = await self._deliver_item(item)
                if ok:
                    self._outbox.remove(item)
                    self._save_outbox()
                    self._settle_sent(item)
                    continue
                await self._after_failure(
                    item, self._last_error or "send failed")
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
        if item.get("kind") == "voice":
            path = str(item.get("path") or "")
            try:
                with open(path, "rb") as f:
                    audio = f.read()
            except OSError:
                return False
            res = await self._post_quiet(
                "sendVoice", obligation=False,
                data=self._threaded({"chat_id": str(self.chat_id),
                                     "caption": _caption_parts(
                                         item.get("caption"))[0]}),
                files={"voice": (os.path.basename(path) or "voice.ogg",
                                 audio)})
            if res is not None:
                self._forget_temp(path)
                self._queue_caption_rest(item)
            return res is not None
        if item.get("kind") == "photo":
            try:
                with open(item.get("path", ""), "rb") as f:
                    res = await self._post_quiet(
                        "sendPhoto", obligation=False,
                        data=self._threaded(
                            {"chat_id": str(self.chat_id),
                             "caption": _caption_parts(
                                 item.get("caption"))[0]}),
                        files={"photo": (os.path.basename(
                            str(item.get("path", ""))), f)})
            except OSError:
                return False
            if res is not None:
                self._queue_caption_rest(item)
            return res is not None
        if item.get("kind") == "doc":
            ok = await self._send_document_once(
                item.get("path", ""), item.get("caption", ""),
                item.get("name") or os.path.basename(
                    str(item.get("path", ""))), obligation=False)
            if ok:
                self._forget_temp(item.get("path", ""))
                self._queue_caption_rest(item)
            return ok
        pairs, overflow = _rendered_split(item.get("text", ""))
        _late = item.get("_late_note")
        if pairs and (_late or self._outbox_note):
            _html, _plain = pairs[0]
            _pre_h = (_late + "\n") if _late else ""
            _pre_p = _pre_h
            if self._outbox_note:
                _pre_h += ("<b>One message didn't get through earlier. Here "
                           "it is:</b>\n")
                _pre_p += "One message didn't get through earlier. Here it is:\n"
            pairs[0] = (_pre_h + _html, _pre_p + _plain)
        sent = False
        for chunk, plain_text in pairs:
            # THE ITEM'S OWN ROW IS THE ROW (main 12-17): every piece of a
            # queued message opened a second row of its own, so a three-piece
            # item left four rows for one thing he was told.
            res = await self._post_quiet(
                "sendMessage", obligation=False,
                json=self._threaded(
                    {"chat_id": self.chat_id, "text": chunk,
                     "parse_mode": "HTML"}))
            if res is None:
                res = await self._post_quiet(
                    "sendMessage", obligation=False,
                    json=self._threaded(
                        {"chat_id": self.chat_id,
                         "text": plain_text[:4000]}))
            if res is None:
                return False
            sent = True
            # the promise has been kept, so it is not made again
            self._outbox_note = False
        if overflow:
            for part in overflow:
                self._queue({"kind": "text", "text": part})
        return sent

    async def _after_failure(self, item: dict, error: str) -> None:
        """Count the failure and decide what kind of failure it is.

        A flood wait is a wait the platform chose, a reconnect is due
        immediately, a dead target is final, and anything unclassified backs
        off - each class exists because a different thing is true about it
        (12-16)."""
        kind, wait = classify_send_error(error)
        if kind == "flood" and wait >= OUTBOX_STALE:
            # the platform refused us for longer than we hold a message:
            # parking it at the cap and coming back inside the stated window
            # is the same defect with a smaller number (12-17)
            if item in self._outbox:
                self._outbox.remove(item)
            self._save_outbox()
            await self._mark_dead(
                item, why=f"refused for {int(wait)}s: longer than we hold "
                          "a message")
            return
        self._failed_attempt(item, error, kind=kind, wait=wait)
        if kind == "dead" and not item.get("notice"):
            # a dead target never succeeds: record it, spend no more budget
            if item in self._outbox:
                self._outbox.remove(item)
            self._save_outbox()
            self._maybe_mark_dead(error)
            await self._mark_dead(item, why=f"dead target: {error}"[:200])
            return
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
            # a notice is the last thing he would hear: it keeps trying
            # until it lands, and is only dropped after a day (12-16)
            age = self._age_of(item)
            if age is not None and age > OUTBOX_NOTICE_AGE:
                if item in self._outbox:
                    self._outbox.remove(item)
                self._save_outbox()
            return
        # a count is not an age: the message keeps trying until it is too
        # old to be worth sending, which is the deadline the owner feels
        # (12-16). The attempts are still counted for the ledger.

    def _failed_attempt(self, item: dict, error: str,
                        kind: str = "unknown", wait: float = 0.0) -> None:
        item["attempts"] = int(item.get("attempts") or 0) + 1
        now = time.time()
        # ONE COMPOSER OF THE DEADLINE (main 12-17): the same function the
        # restart path uses, fed the same three facts, so the wait written
        # here and the wait recomputed from the row can never disagree.
        deadline = retry_deadline({"error_kind": kind, "wait_s": wait,
                                   "last_try": now,
                                   "attempts": item["attempts"],
                                   "ts": item.get("queued_at") or now})
        delay = max((deadline or now) - now, 0.0)
        if kind == "unknown":
            age = self._age_of(item)
            if age is not None and age < OUTBOX_STALE:
                # the floor is derived from the deadline, not a constant: the
                # next attempt has to land while the message is still
                # sendable, or the attempt is spent on a row that is already
                # too old to go out (12-16)
                delay = min(delay, max((OUTBOX_STALE - age) / 2.0, 1.0))
        item["next_at"] = now + delay
        self._save_outbox()
        did = item.get("id")
        if self._store and did:
            try:
                self._store.delivery_attempt(
                    did, f"{kind}: {error}" if error else kind,
                    item["next_at"], kind=kind, wait=wait, now=now)
            except Exception:      # noqa: BLE001
                pass

    def _maybe_mark_dead(self, error: str) -> bool:
        """Mark the target when the failure says it will never accept, and
        only then: a flood or an outage is not a dead address (12-16)."""
        kind, _wait = classify_send_error(error)
        if kind != "dead":
            return False
        if self.dead_target_info():
            # ALREADY MARKED, SO NOTHING IS WRITTEN AND NOTHING IS RECORDED
            # AGAIN (row 12): the first death is the one that stands. The
            # shared record refuses the rewrite too, so this early return
            # saves the call and that is the backstop behind it.
            return True
        self._note_dead_target(error)
        return True

    def _note_dead_target(self, why: str = "") -> None:
        """The target does not accept messages: one record, shared with every
        other door (stick/deadmark.py), so the rule cannot drift into copies.

        Written ONCE per address - the first death is the one recorded, so the
        timestamp he reads keeps its meaning - and the REASON is part of it,
        because "your chat is marked dead" is not something he can act on."""
        from . import deadmark as _dm
        _dm.mark(self._store, DEAD_KEY, self.chat_id, why)

    def dead_target_info(self) -> dict:
        """The mark as he would read it: when, and why. {} when not marked."""
        from . import deadmark as _dm
        return _dm.info(self._store, DEAD_KEY, self.chat_id)

    def target_dead(self) -> bool:
        return bool(self.dead_target_info())

    def _clear_dead_target(self) -> None:
        from . import deadmark as _dm
        _dm.clear(self._store, DEAD_KEY, self.chat_id)

    def _settle_sent(self, item: dict) -> None:
        self._clear_dead_target()
        did = item.get("id")
        if self._store and did:
            try:
                self._store.delivery_sent(did)
            except Exception:      # noqa: BLE001
                pass
        # A LINE HANDED OVER FROM THE OUTBOX STILL BELONGS IN THE RECORD
        # (12-17). Everything else he is told leaves through the funnel, which
        # writes the assistant row; a queued line goes to the wire from here,
        # so a message he received hours late had no row at all - the log-that-
        # lies from the other side. add_message drops an identical line written
        # seconds before, so a re-delivery cannot double it.
        text = str(item.get("text") or "")
        if self._store and text and item.get("kind") in (None, "text"):
            try:
                self._store.add_message("chat", "assistant", text)
            except Exception:      # noqa: BLE001 - a record never blocks a send
                pass

    @staticmethod
    def _late_line(age) -> str:
        """A message that is late says so before it arrives, so it never
        reads as current (12-16)."""
        if age is None:
            when = "earlier"
        else:
            mins = int(age // 60)
            when = (f"{mins} minutes" if mins < 90
                    else f"{round(mins / 60)} hours")
        return f"This was ready {when} ago, so it may be out of date."

    async def _say_late(self, age: float) -> None:
        """The note on its own. The flush does not use this (12-18): a note
        that goes out before a message the next pass drops is a promise with
        nothing behind it, so the note rides in the message's own send."""
        await self._post_quiet(
            "sendMessage", json=self._threaded(
                {"chat_id": self.chat_id, "text": self._late_line(age)}))

    async def _mark_dead(self, item: dict, why: str = "gave up after retries",
                         age: float = 0.0,
                         recoverable: bool = False) -> None:
        """A message that never went through is said once, then left.

        The line itself is queued when it cannot go out now, so he hears it
        when the channel comes back - and a notice that dies is never
        announced again, or a dead target would say so forever (12-16)."""
        did = item.get("id")
        if self._store and did:
            try:
                if recoverable:
                    self._store.delivery_stale(did, why)
                else:
                    self._store.delivery_dead(did, why)
            except Exception:      # noqa: BLE001
                pass
        if item.get("notice"):
            return
        if self.target_dead():
            # nothing can be said to a target that does not accept messages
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
            line = (f"I couldn't deliver this: {summary}. "
                    "It is in the delivery log, so nothing is lost.")
        res = await self._post_quiet(
            "sendMessage", json=self._threaded(
                {"chat_id": self.chat_id, "text": line}))
        if res is None:
            self._queue({"kind": "text", "text": line, "notice": True})

    def deliveries(self, state: str | None = None, limit: int = 20) -> list:
        """The ledger he can open: what was sent, what is pending, what
        failed."""
        if not self._store:
            return []
        try:
            return self._store.delivery_rows(state, limit)
        except Exception:          # noqa: BLE001
            return []

    async def _send_caption_rest(self, rest: str, landed: bool) -> None:
        """The part of a caption past Telegram's cap, as its own message.

        Sent right after a file that landed; queued right behind a file that
        was queued, so the retry delivers both and in order (12-19). No
        reply_to, so it can never be merged into an earlier message."""
        if not rest:
            return
        if landed:
            await self.send(rest)
        else:
            self._queue({"kind": "text", "text": rest})

    def _queue_caption_rest(self, item: dict) -> None:
        """A queued file saved by an earlier build carried its whole caption;
        once it lands from the outbox, what did not fit follows it. Queued,
        not sent, because this runs inside the outbox flush (12-19)."""
        rest = _caption_parts(item.get("caption"))[1]
        if rest:
            self._queue({"kind": "text", "text": rest})

    async def send_document(self, path: str, caption: str = "",
                            name: str | None = None) -> bool:
        """Send a file as a document. `name` is the filename the owner
        reads (Telegram shows it on the message); the path on disk stays
        ours, so the artifact is never renamed. False means there was no
        chat to send to; a refusal from the API raises."""
        if self.chat_id is None:
            return False
        filename = (str(name or "").strip()
                    or os.path.basename(path))[:120]
        caption, rest = _caption_parts(caption)
        if await self._send_document_once(path, caption, filename):
            await self._send_caption_rest(rest, landed=True)
            return True
        # a file he asked for is worth more than a sentence: it rides the
        # same outbox as a failed message and goes out behind the same line
        # (12-16)
        self._queue({"kind": "doc", "path": str(path),
                     "name": filename, "caption": caption})
        await self._send_caption_rest(rest, landed=False)
        return False

    async def _send_document_once(self, path: str, caption: str,
                                  filename: str,
                                  obligation: bool = True) -> bool:
        try:
            with open(path, "rb") as f:
                res = await self._post_quiet(
                    "sendDocument", obligation=obligation,
                    data=self._threaded(
                        {"chat_id": str(self.chat_id),
                         "caption": _caption_parts(caption)[0]}),
                    files={"document": (filename, f)},
                )
        except OSError as e:
            print(f"[send] cannot read {filename}: {e.strerror}", flush=True)
            return False
        if res is None:
            print(f"[send] sendDocument failed: {filename}", flush=True)
            return False
        return True

    async def send_voice(self, audio: bytes, ext: str = "ogg",
                         caption: str = "",
                         reply_to: int | None = None) -> bool:
        """A voice note (ogg/opus or mp3). Caption = the first line."""
        if self.chat_id is None or not audio:
            return False
        caption, rest = _caption_parts(caption)
        data = self._threaded({"chat_id": str(self.chat_id),
                               "caption": caption})
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        res = await self._post_quiet(
            "sendVoice", data=data,
            files={"voice": (f"voice.{ext}", audio)})
        if res is None:
            # a voice note he is waiting for rides the same outbox, so a
            # failed upload is retried, ledgered and said once like any
            # other message (12-16)
            path = ""
            try:
                with tempfile.NamedTemporaryFile(
                        delete=False, suffix="." + (ext or "ogg")) as f:
                    f.write(audio)
                    path = f.name
            except OSError:
                path = ""
            if path:
                self._queue({"kind": "voice", "path": path,
                             "caption": caption})
                await self._send_caption_rest(rest, landed=False)
            return False
        await self._send_caption_rest(rest, landed=True)
        return True

    async def send_photo(self, path: str, caption: str = "",
                         reply_to: int | None = None) -> bool:
        """Send a picture. False means it did not land: the API error is
        retried and logged by _post_quiet, so the caller gets the word and
        can say so instead of counting it as delivered (12-16)."""
        if self.chat_id is None:
            return False
        try:
            if os.path.getsize(path) > self.PHOTO_LIMIT:
                # over the Bot API photo cap: send it as a file instead
                return await self.send_document(path, caption)
        except OSError:
            pass
        caption, rest = _caption_parts(caption)
        data = self._threaded(
            {"chat_id": str(self.chat_id), "caption": caption})
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        with open(path, "rb") as f:
            res = await self._post_quiet(
                "sendPhoto", data=data,
                files={"photo": (os.path.basename(path), f)})
        if res is None:
            self._queue({"kind": "photo", "path": str(path),
                         "caption": caption})
            await self._send_caption_rest(rest, landed=False)
            return False
        await self._send_caption_rest(rest, landed=True)
        return True

    # Bot API photo cap; anything bigger must travel as a document
    PHOTO_LIMIT = 10 * 1024 * 1024

    async def send_album(self, paths: list, caption: str = "",
                         reply_to: int | None = None) -> bool:
        """Photos as one media group (Telegram caps groups at 10); the
        caption rides on the first item. Files open only for the send.
        A group with any file over 10MB goes as documents, and a failed
        group is resent as documents. Returns True when it landed."""
        if self.chat_id is None or not paths:
            return False
        caption, rest = _caption_parts(caption)
        ok = True
        for i in range(0, len(paths), 10):
            group = paths[i:i + 10]
            cap = caption if i == 0 else ""
            kind = "photo"
            try:
                if any(os.path.getsize(p) > self.PHOTO_LIMIT for p in group):
                    kind = "document"   # oversized photos only send as files
            except OSError:
                kind = "document"
            landed = await self._send_group(group, kind, cap, reply_to)
            if not landed and kind == "photo":
                # album rejected: resend the same files as documents
                landed = await self._send_group(group, "document", cap,
                                                reply_to)
            ok = ok and landed
        if ok:
            # an album that failed is the caller's to resend whole (it falls
            # back to files, caption and all), so only a landed one owes
            # its caption's rest here (12-19)
            await self._send_caption_rest(rest, landed=True)
        return ok

    async def _send_group(self, group: list, kind: str, caption: str,
                          reply_to: int | None) -> bool:
        media, files, handles = [], {}, []
        try:
            for j, p in enumerate(group):
                key = f"file{j}"
                f = open(p, "rb")
                handles.append(f)
                files[key] = (os.path.basename(p), f)
                item = {"type": kind, "media": f"attach://{key}"}
                if j == 0 and caption:
                    item["caption"] = _caption_parts(caption)[0]
                media.append(item)
            data = self._threaded({"chat_id": str(self.chat_id),
                    "media": json.dumps(media)})
            if reply_to:
                data["reply_to_message_id"] = str(reply_to)
            res = await self._post_quiet("sendMediaGroup", data=data,
                                         files=files)
            return res is not None
        except OSError:
            return False
        finally:
            for f in handles:
                f.close()

    async def react(self, message_id: int, emoji: str = "\U0001f440") -> bool:
        """A message reaction. Fire-and-forget for decoration, but it reports
        whether it landed: a caller that asked for the reaction as the
        outcome must not be told it worked when it did not (12-17)."""
        if self.chat_id is None or not message_id:
            return False
        try:
            await self._post("setMessageReaction", json={
                "chat_id": self.chat_id, "message_id": message_id,
                "reaction": [{"type": "emoji", "emoji": emoji}]})
            return True
        except Exception as e:
            # cosmetic, but invisible failures hid a completion-reaction
            # bug once: log every failure
            print(f"[react] {emoji} on {message_id} failed: "
                  f"{type(e).__name__}: {e}", flush=True)
            return False

    async def answer_inline(self, inline_id: str, query: str,
                            offset: int = 0, catalog=None) -> None:
        """Answer an inline query with the command picker (find 35).

        He types @botname and a word in any chat and gets every command, not
        the capped menu. The tap sends the command as an ordinary message
        from him, so it dispatches down the same path as typing it."""
        if catalog is None:
            from .agent import Stick    # lazy: agent imports this module
            catalog = Stick.COMMANDS
        results, nxt = inline_results(catalog, query, offset)
        payload = {"inline_query_id": inline_id, "results": results,
                   "cache_time": 5}
        if nxt:
            payload["next_offset"] = nxt
        await self._post("answerInlineQuery", json=payload)

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            await self._post("answerCallbackQuery",
                             json={"callback_query_id": callback_id,
                                   "text": text[:190]})
        except (httpx.HTTPError, RuntimeError):
            pass

    async def edit_message(self, message_id: int, text: str,
                           verbatim: bool = False) -> bool:
        """Replace a message he is already reading. An edit is a message
        like any other, so it passes the same rules a send does, in the
        same place: the rules that lived only in send() were missing from
        every edit path, and an edit is what the heartbeat sends most of
        (live 12-10: the edit path ran only the markdown strip, so a
        narration sentence survived any message we edited in place).

        THE ONE EDIT THAT WAS NOT A SEND AT ALL (main 12-17): this used to
        post through _post with a bare try/except, so an edit that failed
        left no row, no classification and no trace, and the merge in send()
        read that silence as success - it kept the old id, counted a merge,
        and the line never reached him. It goes through _post_quiet now, like
        every other line that leaves: retried, classified, traced, and
        recorded against the same obligation row. Returns True only when
        Telegram took the edit; a caller that needs the words read has to
        send them when this returns False.

        verbatim: the text is quoted material - an approval card's exact
        command - which send() also leaves raw, for the same reason: a
        command must reach him as it will run, not as our prose rules
        would rewrite it."""
        if self.chat_id is None or not message_id:
            return False
        text = str(text or "").replace("\x00", "")
        if not verbatim:
            text = _plain(outgoing_text(strip_placeholders(text)))
        # S8: a registered secret never reaches the chat, on any path
        text = redact_literals(text)
        if not text:
            # nothing left to say: what is on screen stays, rather than a
            # message he may still be reading being blanked
            return False
        res = await self._post_quiet("editMessageText", json={
            "chat_id": self.chat_id, "message_id": message_id,
            "text": text[:4000]})
        if res is not None:
            return True
        # AN EDIT THAT FAILED IS A LINE HE DID NOT GET (main 12-17), and it is
        # the same doubt a failed send is: if it may have landed the words are
        # recorded against the row it opened and spoken on the next send that
        # works, never repeated. A failure that provably never left records no
        # doubt, because the caller may still get the words out another way
        # (send()'s merge resends the fragment, a card says its line alone).
        if self._last_ambiguous:
            self._note_unconfirmed(text, f"edit: {self._last_error}")
        return False

    async def say_raw(self, text: str, reply_to: int | None = None) -> bool:
        """Words that must arrive as written, as their own message.

        The fallback for an edit that did not land on something he has to act
        on: an approval card whose buttons are still on screen, quoting the
        command he approved. The text goes as it is - none of the prose rules,
        the same reason edit_message takes verbatim - and through the send
        path, so it has a row, retries, a classification and a trace like
        every other line."""
        if self.chat_id is None or not str(text or "").strip():
            return False
        payload = {"chat_id": self.chat_id, "text": str(text)[:4000]}
        if reply_to:
            payload["reply_to_message_id"] = str(reply_to)
        res = await self._post_quiet("sendMessage", json=payload)
        return res is not None

    async def typing(self) -> None:
        if self.chat_id is None:
            return
        try:
            await self._post("sendChatAction",
                             json={"chat_id": self.chat_id, "action": "typing"})
        except (httpx.HTTPError, RuntimeError):
            pass

    def typing_start(self) -> None:
        """O: show typing immediately and resend every 4s until
        typing_stop; one loop no matter how many starts."""
        if self._typing_task is not None and not self._typing_task.done():
            return
        self._typing_stop.clear()
        self._typing_task = asyncio.create_task(self._typing_run())

    async def _typing_run(self) -> None:
        t0 = asyncio.get_running_loop().time()
        while not self._typing_stop.is_set() \
                and asyncio.get_running_loop().time() - t0 < TYPING_CAP:
            await self.typing()
            try:
                await asyncio.wait_for(self._typing_stop.wait(),
                                       TYPING_RESEND)
            except asyncio.TimeoutError:
                pass

    async def typing_stop(self) -> None:
        """Idempotent stop; safe when typing never started."""
        self._typing_stop.set()
        task = self._typing_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, 2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()

    async def file_bytes(self, file_id: str) -> bytes:
        info = await self._post("getFile", json={"file_id": file_id})
        url = f"{API}/file/bot{self.token}/{info['file_path']}"
        r = await self._client.get(url, timeout=60)
        r.raise_for_status()
        return r.content


_MD_PATTERNS = [
    (_re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (_re.compile(r"__(.+?)__"), r"\1"),
    (_re.compile(r"`([^`\n]+)`"), r"\1"),
    (_re.compile(r"(?m)^#{1,3}\s+"), ""),
]

# a fence line is ``` or ```lang and nothing else; an inline span is a run
# in backticks on one line
_FENCE_LINE = _re.compile(r"^[ \t]*```[A-Za-z0-9_+.#-]*[ \t]*$")
_INLINE_SPAN = _re.compile(r"`[^`\n]+`")


def _outside_code(text: str, fn, code_fn=None) -> str:
    """Apply `fn` to the parts of a text that are not code.

    A fence and a span in backticks are code, not markup: `**kwargs` is a
    call, `2**8` is 256, `__init__` is a name and a `#` at column zero is a
    comment. Stripping emphasis over them handed him `def __init__(self,
    kwargs)` and "That is 28 = 256 bytes" on every channel (12-16).
    `code_fn`, when given, is applied to an inline span as a whole, so a
    channel with no inline code can drop the backticks without the rules
    ever seeing what is inside."""
    def prose(part: str) -> str:
        out, last = [], 0
        for m in _INLINE_SPAN.finditer(part):
            out.append(fn(part[last:m.start()]))
            span = m.group(0)
            out.append(code_fn(span) if code_fn else span)
            last = m.end()
        out.append(fn(part[last:]))
        return "".join(out)

    lines = str(text or "").split("\n")
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            out.append(prose("\n".join(buf)))
            buf.clear()

    i, n = 0, len(lines)
    while i < n:
        if not _FENCE_LINE.match(lines[i]):
            buf.append(lines[i])
            i += 1
            continue
        close = next((j for j in range(i + 1, n)
                      if _FENCE_LINE.match(lines[j])), n)
        flush()
        out.append("\n".join(lines[i:close + 1]))
        i = close + 1
    flush()
    return "\n".join(out)


# ---- tables and checklists, built once for every outbound render ---------
#
# Telegram has no table element and no checkbox: a pipe table arrives as a
# wall of pipes, unreadable at phone width, and a checklist arrives as
# "[ ]". Both are built into the source before it is split, so the rich
# render and the plain fallback carry the same rows and the chunker can
# never cut a table in half. A fence is never touched: a table inside code
# is code.

_CHECK_ITEM = _re.compile(r"^(\s*[-*+]\s+)\[([ xX])\]\s*(.*)$")
_URLISH = _re.compile(r"https?://|www\.", _re.IGNORECASE)
_TABLE_SEP = _re.compile(
    r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _table_cells(line: str):
    """Cells of one pipe-table row, or None when the line is not a row."""
    s = str(line).strip()
    if "|" not in s:
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, i = [], "", 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and s[i + 1:i + 2] == "|":
            cur += "|"
            i += 2
            continue
        if ch == "|":
            cells.append(cur.strip())
            cur = ""
            i += 1
            continue
        cur += ch
        i += 1
    cells.append(cur.strip())
    return cells


PRE_TABLE_COLS = 36   # past this a pre block is clipped at phone width


def _cell_text(cell: str) -> str:
    """One cell as it reads inside a pre block: markers gone, one line.
    A pre block has no clickable text and no room for a URL, so a cell
    carrying a link never reaches one - _pre_table refuses the table and
    the labelled form keeps the address. This strips a label as a last
    resort only, for a link shape _LINK_RE itself does not match."""
    t = str(cell or "")
    for pat, rep in _MD_PATTERNS:
        t = pat.sub(rep, t)
    t = _LINK_RE.sub(lambda m: m.group(1), t)
    return " ".join(t.split())


def _pre_table(rows: list) -> list:
    """A table small enough to read side by side, as a pre block with the
    columns padded to their widest cell and the header ruled off. Empty
    when it would run past the screen edge: a clipped table loses its
    right-hand columns, which is worse than labelled lines."""
    # a pre block cannot carry a link: its text is not clickable and the
    # URL would make it wide anyway. Measured on the cell as written, not
    # after the label replaced it, or a short label would keep the table
    # narrow and the address would vanish with nothing saying it was there.
    if any(_URLISH.search(str(c)) or _LINK_RE.search(str(c))
           for r in rows for c in r):
        return []
    grid = [[_cell_text(c) for c in r] for r in rows]
    ncol = max(len(r) for r in grid)
    grid = [(r + [""] * ncol)[:ncol] for r in grid]
    widths = [max(len(r[i]) for r in grid) for i in range(ncol)]
    if ncol < 2 or sum(widths) + 2 * (ncol - 1) > PRE_TABLE_COLS:
        return []

    def line(cells) -> str:
        return "  ".join(c.ljust(w)
                         for c, w in zip(cells, widths)).rstrip()

    out = ["```", line(grid[0]), "  ".join("-" * w for w in widths)]
    out += [line(r) for r in grid[1:]]
    out.append("```")
    return out


def _table_lines(rows: list) -> list:
    """One line per row. Two columns read as label and value; a wider table
    names each value with its own column, because a phone wraps a
    fixed-width table into nonsense and a screenshot of it is worse."""
    head = rows[0]
    body = rows[1:]
    ncol = max([len(head)] + [len(r) for r in body])
    wide = ncol > 2
    if not body:
        return [" · ".join(c for c in head if c)]
    out = []
    for cells in body:
        cells = (cells + [""] * ncol)[:ncol]
        if not any(cells):
            continue
        key, rest = cells[0], cells[1:]
        if not wide:
            val = " · ".join(c for c in rest if c)
            out.append(f"**{key}**: {val}" if key and val else (key or val))
            continue
        parts = []
        for k, v in enumerate(rest):
            if not v:
                continue
            label = head[k + 1].strip() if k + 1 < len(head) else ""
            parts.append(f"{label}: {v}" if label else v)
        joined = " · ".join(parts)
        out.append(f"**{key}**: {joined}" if key and joined
                   else (key or joined))
    return out


def _structure(text: str) -> str:
    """Tables and checklists, built into the source. Idempotent."""
    lines = str(text or "").split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        if _FENCE_LINE.match(lines[i]):
            close = next((j for j in range(i + 1, n)
                          if _FENCE_LINE.match(lines[j])), n)
            out.extend(lines[i:close + 1])
            i = close + 1
            continue
        first = _table_cells(lines[i])
        if (first is not None and i + 1 < n
                and _table_cells(lines[i + 1]) is not None
                and _TABLE_SEP.match(lines[i + 1])):
            rows = [first]
            j = i + 2
            while j < n:
                nxt = _table_cells(lines[j])
                if nxt is None:
                    break
                rows.append(nxt)
                j += 1
            out.extend(_pre_table(rows) or _table_lines(rows))
            i = j
            continue
        m = _CHECK_ITEM.match(lines[i])
        if m:
            box = "☑" if m.group(2).lower() == "x" else "☐"
            out.append(f"{m.group(1)}{box} {m.group(3)}".rstrip())
            i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _plain(text: str) -> str:
    """Outgoing text renders raw: strip markdown markers (worker reports
    and model replies sometimes carry **bold** or ## headings). Code is
    left exactly as written - a fallback send must not hand him code that
    will not run (12-16)."""
    def inline(t: str) -> str:
        for pat, rep in _MD_PATTERNS:
            t = pat.sub(rep, t)
        return t

    return scrub_ids(_outside_code(_structure(text), inline,
                                   code_fn=lambda s: s[1:-1]))


def _split(text: str, limit: int = 4000) -> list[str]:
    """Split for Telegram's 4096 cap. The rules are shared with every other
    channel (msgshape): between paragraphs, then lines, then list items,
    then sentences, then words - never inside a URL, never between a list
    marker and its item, and a code fence is closed and reopened across the
    parts rather than left dangling."""
    from .msgshape import split as _shape_split
    return _shape_split(text, limit)


def _esc(text: str) -> str:
    """HTML-escape for Telegram: &, <, > (and quotes inside attributes)."""
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


_FENCE_RE = _re.compile(r"```(\w*)\n?(.*?)```", _re.DOTALL)
_CODE_RE = _re.compile(r"`([^`\n]+)`")
_LINK_RE = _re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BOLD_RE = _re.compile(r"\*\*([^*\n]+)\*\*|__([^_\n]+)__")
# style bodies must start and end with a non-space, so arithmetic
# ("5 * 3 * 2") and globs ("*.log *.tmp") never italicize
_ITALIC_RE = _re.compile(
    r"(?<![A-Za-z0-9*])\*(\S(?:[^*\n]*\S)?)\*(?![A-Za-z0-9*])"
    r"|(?<![A-Za-z0-9_])_(\S(?:[^_\n]*\S)?)_(?![A-Za-z0-9_])")
_STASH = "\x00%d\x00"
# a heading is a line that STARTS with one to six hashes and a space: "issue
# #42" and "#!/bin/bash" are not headings, and the space is [ \t] so a bare
# "##" line cannot swallow the blank line under it (12-17)
_HEADING_RE = _re.compile(r"(?m)^#{1,6}[ \t]+")

_HOSTISH_RE = _re.compile(
    r"^(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:/\S*)?$",
    _re.IGNORECASE)


def _label_host(label: str):
    """The host a link label names, when the label itself looks like a
    domain or URL ('google.com', 'https://x.dev/a'); None for plain words."""
    m = _HOSTISH_RE.match(label.strip())
    return m.group(1).lower() if m else None


def _url_host(url: str) -> str:
    host = url.split("//", 1)[-1].split("/", 1)[0].lower()
    return host[4:] if host.startswith("www.") else host


def _link_html(m) -> str:
    """<a> for [label](url) on already-escaped text. A label that names a
    different host than the target would hide where the link goes, so the
    real URL is printed instead of linking the label."""
    label, url = m.group(1), m.group(2)
    if _label_host(label) not in (None, _url_host(url)):
        return url
    return '<a href="%s">%s</a>' % (url.replace('"', "&quot;"), label)


def _md_to_html(text: str) -> str:
    """Render the small markdown the agent writes (bold, italic, inline
    code, fenced blocks, links; list lines stay literal dashes) as Telegram
    HTML. Anything else is escaped, so model output can never inject
    markup. Code is stashed before escaping so formatting chars inside it
    stay literal."""
    text = _structure(text)
    stashed: list[str] = []

    def stash(html: str) -> str:
        stashed.append(html)
        return _STASH % (len(stashed) - 1)

    def fence(m) -> str:
        lang, body = m.group(1), _esc(m.group(2).strip("\n"))
        if lang:
            return stash(f'<pre><code class="language-{_esc(lang)}">'
                         f"{body}</code></pre>")
        return stash(f"<pre>{body}</pre>")

    text = _FENCE_RE.sub(fence, text)
    text = _CODE_RE.sub(lambda m: stash(f"<code>{_esc(m.group(1))}</code>"),
                        text)
    text = _esc(text)
    # A HEADING IS ITS WORDS (12-17). Telegram has no heading style, and the
    # other two doors already drop the hashes (msgshape.for_whatsapp,
    # for_plain), so the rich renderer was the one door that showed him
    # "## What changed" - and the plain fallback for the same text read
    # better than the rich one did. Fences and inline code are stashed above,
    # so a `# comment` in code is untouched.
    text = _HEADING_RE.sub("", text)
    # links are stashed like code, before bold/italic: style markers
    # inside a label or URL stay literal and never break the anchor
    text = _LINK_RE.sub(lambda m: stash(_link_html(m)), text)
    text = _BOLD_RE.sub(
        lambda m: "<b>%s</b>" % (m.group(1) or m.group(2)), text)
    # AN UNCLOSED BOLD SUPPRESSES ITALIC (main 12-17). `**a *b** c` used to
    # render as `**a <i>b*</i> c`: the inner pair converted even though the
    # bold never closed, so he typed asterisks and got one word in italics.
    # After the bold pass any `**` still in the text is a marker no bold match
    # consumed, and the rule is that the REST OF ITS LINE stays literal -
    # line-scoped because italic is line-scoped. Nothing here can unbalance a
    # tag: it only ever converts less.
    _stray = text.find("**")
    if _stray < 0:
        text = _ITALIC_RE.sub(
            lambda m: "<i>%s</i>" % (m.group(1) or m.group(2)), text)
    else:
        _nl = text.find("\n", _stray)
        _line_end = len(text) if _nl < 0 else _nl
        _before, _literal, _after = (text[:_stray], text[_stray:_line_end],
                                     text[_line_end:])
        _before = _ITALIC_RE.sub(
            lambda m: "<i>%s</i>" % (m.group(1) or m.group(2)), _before)
        _after = _ITALIC_RE.sub(
            lambda m: "<i>%s</i>" % (m.group(1) or m.group(2)), _after)
        text = _before + _literal + _after
    for i, html in enumerate(stashed):
        text = text.replace(_STASH % i, html)
    return text


TG_LIMIT = 4096   # Telegram's hard per-message character cap
MAX_CHUNKS = 10    # past this, the rest follows as its own delivery
OUTBOX_CAP = 20    # messages kept for a later retry; a wedged send is bounded
OUTBOX_TRIES = 6   # attempts before a message is marked dead, not retried
OUTBOX_LATE = 300       # seconds after which a delivered message says it is late
OUTBOX_STALE = 3600     # seconds after which a queued message is not sent at all
OUTBOX_NOTICE_AGE = 24 * 3600   # a notice is kept this long, then dropped
OUTBOX_RETRY_MAX = 600          # the longest gap between attempts
OUTBOX_ABANDON = 7 * 24 * 3600  # a stale row is abandoned only after this
FLOOD_SLACK = 2.0               # land just after the platform's own deadline
FLOOD_CAP = 15 * 60.0           # the longest a flood wait may park a retry
FLOOD_WAIT = _re.compile(
    r"(?:retry|flood)[ _-]*(?:after|in|wait)[ :]*([0-9]+(?:\.[0-9]+)?)",
    _re.I)
RECONNECT_SIGNS = ("reconnect", "connection reset", "broken pipe",
                   "server disconnected", "connection aborted",
                   "remote protocol error", "eof occurred")
DEAD_KEY = "tg_dead_target"       # the shared dead-mark record, one per address
DEAD_SIGNS = ("chat not found", "bot was blocked", "blocked by the user",
              "user is deactivated", "peer_id_invalid", "chat_id is empty",
              "forbidden", "not enough rights", "403")


# A FAILURE THAT MAY HAVE BEEN A DELIVERY (12-17). res is None from
# _post_quiet means every attempt failed, and for half of these the request
# had already gone in: a read timeout, a reset, a 5xx after the call was
# accepted. Retrying there sends the same words to a real person twice, so
# these are never retried and never queued - the ledger's own word for it is
# unconfirmed (store.delivery_unconfirmed), which says "it left and nothing
# said it landed" and is never re-sent automatically.
MAY_HAVE_LANDED_SIGNS = (
    "timeout", "timed out", "readtimeout", "connection reset",
    "connection aborted", "broken pipe", "server disconnected",
    "remote protocol error", "remotedisconnected", "incomplete read",
    "eof occurred", "reconnect", "502", "503", "504", "500",
    "bad gateway", "gateway timeout", "internal server error",
    "service unavailable")
# and the ones where it provably never left: no connection was ever made, or
# the request was refused before anything could be written
NEVER_LEFT_SIGNS = (
    "connecterror", "connect timeout", "connecttimeout", "connection refused",
    "name or service not known", "nodename nor servname",
    "temporary failure in name", "getaddrinfo", "certificate", "ssl",
    "unreachable", "network down", "network is down", "no route to host",
    "network is unreachable", "network unreachable")


_API_CODE = _re.compile(r"""['"]error_code['"]:\s*(\d{3})""")


def _api_error_code(exc: BaseException) -> int | None:
    """The Bot API's error_code inside a failed call's words, or None for a
    failure that never got an API answer (a timeout, a reset)."""
    m = _API_CODE.search(str(exc or ""))
    return int(m.group(1)) if m else None


def retry_deadline(row: dict) -> float | None:
    """When this row may be tried again, computed from the row itself.

    The kind of failure, the wait the platform asked for and the time of the
    last attempt are columns now, not a prefix inside an error string, so a
    restart that lost the in-memory queue can still say whether a flood row
    is due yet. ``None`` means never: a dead target never succeeds.

    One composer: the failure path and the restart path both come through
    here, so they cannot disagree about a deadline."""
    kind = str(row.get("error_kind") or "")
    try:
        wait = float(row.get("wait_s") or 0.0)
    except (TypeError, ValueError):
        wait = 0.0
    try:
        stamp = float(row.get("last_try") or row.get("ts") or 0.0)
    except (TypeError, ValueError):
        stamp = 0.0
    try:
        attempts = int(row.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    if kind == "dead":
        return None
    if kind == "flood":
        # the platform already decided how long to wait, and the cap keeps a
        # huge or bogus value from parking the retry past our own deadline
        return stamp + min(max(wait, 0.0), FLOOD_CAP) + FLOOD_SLACK
    if kind == "reconnect":
        return stamp        # only the adapter can fix it, not a timer
    return stamp + min(OUTBOX_BACKOFF * (2 ** max(attempts - 1, 0)),
                       OUTBOX_RETRY_MAX)


def may_have_landed(error: str) -> bool:
    """Whether a failed send may have reached him anyway.

    True for anything not provably a non-delivery. A send that decides "it did
    not leave" about a request it cannot see is how the same words reach a
    real person twice, and a duplicate is worse than a delay."""
    low = str(error or "").lower()
    if not low:
        return False
    if any(sign in low for sign in NEVER_LEFT_SIGNS):
        return False
    if any(sign in low for sign in MAY_HAVE_LANDED_SIGNS):
        return True
    if classify_send_error(low)[0] in ("dead", "flood"):
        return False        # refused outright, or told to wait: nothing sent
    return True             # an error nobody recognises is not proof


def classify_send_error(error: str) -> tuple:
    """What kind of failure this is, and how long the platform said to wait.

    Four classes, because a different thing is true about each: a flood wait
    is a wait the platform already chose; a reconnect is fixed by the adapter
    and waiting helps nothing; a dead target never succeeds; and anything
    else is unknown, which is a real answer. A classifier that guesses a
    class from a string it does not recognise is worse than none - it would
    treat a dead target as a flood wait (12-16).
    """
    e = str(error or "")
    low = e.lower()
    m = FLOOD_WAIT.search(low)
    if m:
        return "flood", float(m.group(1))
    if "429" in low or "too many requests" in low or "rate limit" in low \
            or "flood" in low:
        return "flood", 0.0
    if any(sign in low for sign in RECONNECT_SIGNS):
        return "reconnect", 0.0
    if any(sign in low for sign in DEAD_SIGNS):
        return "dead", 0.0
    return "unknown", 0.0
OUTBOX_BACKOFF = 30.0   # seconds; doubles per attempt, capped at an hour
OUTBOX_KEY = "tg_outbox"


def _cap_chunks(sources: list[str]) -> tuple[list[str], list[str]]:
    """(this burst, the rest). A reply longer than the cap is not
    truncated and nothing is dropped: the tail is handed back so the caller
    can deliver it after the burst (12-16)."""
    if len(sources) <= MAX_CHUNKS:
        return sources, []
    return sources[:MAX_CHUNKS], sources[MAX_CHUNKS:]


def _cap_sources(source: str) -> list[str]:
    """Source chunks whose rendered HTML fits one message. Escaping and
    reopened fences can expand markup past the cap even when the source
    fit, so shrink the source proportionally and re-render until it fits."""
    html = _md_to_html(source)
    if len(html) <= TG_LIMIT or len(source) <= 1:
        return [source]
    keep = max(1, len(source) * TG_LIMIT // len(html) - 10)
    parts = _split(source, limit=keep)
    if len(parts) <= 1:
        # one unbreakable line: hard-wrap the source; a cut fence renders
        # its markers as literal backticks, which is fine
        parts = [source[i:i + keep] for i in range(0, len(source), keep)]
    out = []
    for p in parts:
        out.extend(_cap_sources(p))
    return out


def _burst(text: str) -> tuple[list[str], list[str]]:
    """(source parts for this burst, source parts that did not fit it):
    each part renders to one message under the cap."""
    text = text.replace("\x00", "")   # NUL breaks the API and the stash
    sources = []
    for source in _split(scrub_ids(_structure(text))):
        sources.extend(_cap_sources(source))
    return _cap_chunks(sources)


def _rendered_split(text: str) -> tuple[list, list[str]]:
    """(pairs for this burst, source parts that did not fit it).

    Each pair is the rich chunk and the same words stripped, so a parse
    rejection can fall back without losing anything. The parts past
    MAX_CHUNKS are returned rather than dropped, so a long answer is split
    and delivered, never truncated (12-16)."""
    head, rest = _burst(text)
    return [(_md_to_html(src), _plain(src)) for src in head], rest


def _rendered(text: str) -> list:
    """(html, plain) pairs per message, for callers that send one burst."""
    return _rendered_split(text)[0]


def _rich(text: str) -> list[str]:
    """HTML chunks, one per message; each fits Telegram's cap."""
    return [html for html, _ in _rendered(text)]


class NullTG:
    """App-only mode: no Telegram. Same surface, every call is a no-op;
    the app API (mirror) is the only front door."""

    chat_id = 0
    # THERE IS NO MESSAGE ID TO GIVE (12-17). send answers 0 because this
    # transport has no ids, not because nothing went: the app mirror has the
    # line. Said once, here, so the funnel can tell the two apart.
    has_message_ids = False

    def __init__(self, *a, **k):
        pass

    async def setup(self):
        pass

    async def close(self):
        pass

    async def poll(self):
        await asyncio.sleep(3600)
        return []

    async def send(self, text, reply_to=None, buttons=None):
        return 0

    async def send_proactive(self, text, **kw):
        return 0

    async def send_document(self, path, caption="", name=None):
        # THE APP TOOK THE FILE (12-17). App-only mode has no chat, but the app
        # mirror is the front door and it has the file, so a document here did
        # go out: None said "nothing happened", which made a delivery the app
        # shows uncounted and left the task open for the silence sweep.
        return True

    async def send_photo(self, path, caption="", *a, **k):
        pass

    async def send_voice(self, audio, ext="ogg", caption="", reply_to=None):
        return False        # app-only: the text reply is the reply

    async def send_album(self, paths, caption="", reply_to=None):
        return True

    async def react(self, message_id, emoji=""):
        # there is no channel at all, so nothing was sent: False, so a caller
        # never says it asked something that was never asked (12-17)
        return False

    async def answer_callback(self, callback_id, text=""):
        pass

    async def edit_message(self, message_id, text, verbatim=False):
        pass

    async def typing(self):
        pass

    def typing_start(self):
        pass

    async def typing_stop(self):
        pass

    async def file_bytes(self, file_id):
        raise OSError("no Telegram in app-only mode")
