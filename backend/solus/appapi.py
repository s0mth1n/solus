"""App <-> agent HTTP API (docs/APP_INTERFACE.md v1).

A small loopback server on stdlib asyncio, no new deps. The app is a second
front door to the same agent loop. Replies reach the app through a sqlite
outbox with a seq number, so nothing is lost while the app is closed: the
app reconnects to /v1/events?since=<seq> and replays what it missed.

The module never imports agent.py. The agent hands it:
  on_message(item: dict)            async or sync, same shape the Telegram
                                    poller queues (text, message_id, ...)
  on_approval(id: str, yes: bool)   async or sync, returns True when the id
                                    was pending, False when unknown
  out_dir                           folder GET /v1/file/<name> serves from

Wiring (one line in agent.py): `appapi.register(self)`, then run
`await self.appapi.serve()` as one of the run loops, and call
`self.appapi.emit("reply", text=...)` next to each Telegram send.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import mimetypes
import os
import re
import secrets
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import filelinks
from . import buildinfo
from .visible import scrub_ids

from . import releases as _releases

VERSION = _releases.version()      # the release number in VERSION, not a literal
HOST = "127.0.0.1"
PORT = 8787

EVENT_TYPES = ("reply", "react", "file", "approval", "progress", "proactive",
               "turn_start", "turn_end", "tool_call", "stop", "paused",
               "delta", "approval_resolved", "reasoning", "memory_file",
               "boundary", "queued", "import_progress")
MAX_ATTACHMENT = 50 * 1024 * 1024       # agent-side cap per attachment
MAX_BODY = 4 * MAX_ATTACHMENT           # whole request, base64 included
MAX_TEXT = 100_000
MAX_HEADER = 16 * 1024
MAX_OUTBOX = 5000                       # rows kept for replay
MAX_REASONING = 200                     # own ring: never evicts approvals
LOCK_TRIES = 5
LOCK_SECONDS = 60.0
KEEPALIVE = 15.0

SCHEMA_SQL = [
    """CREATE TABLE IF NOT EXISTS app_outbox (
         seq INTEGER PRIMARY KEY AUTOINCREMENT,
         type TEXT NOT NULL,
         payload TEXT NOT NULL,
         ts REAL NOT NULL)""",
    # Permanent chat log for the app's history screen. Unlike app_outbox
    # (a replay buffer, pruned) this keeps every message until the owner
    # clears the chat. role is "user" or "agent".
    """CREATE TABLE IF NOT EXISTS app_history (
         id INTEGER PRIMARY KEY AUTOINCREMENT,
         role TEXT NOT NULL,
         type TEXT NOT NULL,
         text TEXT,
         extra TEXT,
         ts REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_app_history_ts ON app_history(ts)",
    # Full-text index over the chat log for /v1/history/search. External
    # content, kept in step by the two triggers; rows written before it
    # existed are backfilled by a rebuild at startup. It indexes the same
    # stored, id-scrubbed text /v1/history serves, so a search hit can
    # never show more than the history screen would.
    """CREATE VIRTUAL TABLE IF NOT EXISTS app_history_fts USING fts5(
         text, content='app_history', content_rowid='id')""",
    """CREATE TRIGGER IF NOT EXISTS app_history_fts_ai
         AFTER INSERT ON app_history BEGIN
         INSERT INTO app_history_fts(rowid, text) VALUES (new.id, new.text);
       END""",
    """CREATE TRIGGER IF NOT EXISTS app_history_fts_ad
         AFTER DELETE ON app_history BEGIN
         INSERT INTO app_history_fts(app_history_fts, rowid, text)
           VALUES ('delete', old.id, old.text);
       END""",
]
HISTORY_TYPES = ("reply", "file", "proactive", "boundary")
HISTORY_DEFAULT = 50
HISTORY_MAX = 200

# ---- the read-only page (row 110, off by default) ----
# One page over the JSON routes the app already reads. It is a view, not a
# store: every figure on it comes out of /v1/health, /v1/usage, /v1/history
# or the /v1/events replay, through the same code that answers those routes.
# It only answers GET, it is only offered when services.app_dashboard is on,
# and it is only offered on a loopback bind.
DASHBOARD_HISTORY = 20                  # messages shown, one /v1/history page
DASHBOARD_EVENTS = 200                  # events read back from the replay
DASHBOARD_USAGE_DAYS = 7
_FORWARDED = ("x-forwarded-for", "forwarded", "x-real-ip")


def _loopback_host(host) -> bool:
    """True for a bind that only this machine can reach."""
    import ipaddress
    h = str(host or "").strip().strip("[]")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False                    # "", "0.0.0.0" is not, a name is not


class _Capture:
    """A writer that keeps what a route wrote, so the page can read a route's
    own answer instead of asking the store a second time."""

    def __init__(self):
        self.buf = bytearray()

    def write(self, data: bytes) -> None:
        self.buf += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    def get_extra_info(self, _name, default=None):
        return default


def schema() -> list:
    """Tables this module owns (interface contract in docs/PLAN.md)."""
    return list(SCHEMA_SQL)


def tools() -> list:
    """No model-facing tools: the app talks to the agent over HTTP."""
    return []


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")


def safe_name(name) -> str:
    """A bare file name: no path parts, no odd chars, never empty."""
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = _SAFE_NAME.sub("_", name).strip(" .")[:120]
    return name or "file"


def load_token(data_dir: str) -> str:
    """Read the bearer token, creating a random one (mode 0600) on first run."""
    path = os.path.join(data_dir, "app_token")
    try:
        with open(path, "r", encoding="utf-8") as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    os.makedirs(data_dir, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    return tok


class _Bad(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status
        self.msg = msg


def _redact_deep(v):
    """Secrets hidden in every string of an event, nested or not."""
    from .redact import redact
    if isinstance(v, str):
        return redact(v) if len(v) >= 8 else v
    if isinstance(v, dict):
        return {k: _redact_deep(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_redact_deep(x) for x in v]
    return v


def _strict_id(raw) -> int:
    """A whole-number id: not a bool, float or numeric string."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _Bad(400, "missing id")
    return raw


_REASONS = {200: "OK", 202: "Accepted", 400: "Bad Request", 409: "Conflict",
            401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
            405: "Method Not Allowed", 409: "Conflict", 408: "Request Timeout",
            413: "Payload Too Large", 429: "Too Many Requests", 502: "Bad Gateway",
            500: "Internal Server Error"}


# ---- one-time consent pages (/c/ approve, /s/ secret entry) ----
# These two prefixes are the only routes answered before the app's bearer
# token, because the link's own token IS the credential. Everything else
# still needs the token.

def _consent_path(path: str) -> bool:
    # /f/ is the enrolment page (row 56). Checked before widening: the only
    # thing served under /f/ is the factor enrolment page, which is the one
    # route that shows an otpauth seed, so it belongs behind the same
    # token-only rule as the other two rather than the app's token.
    # /r/ is the show-once page for a password Solus generated (issue 100):
    # the link's token is its only credential, like the other three.
    return path.startswith(("/c/", "/s/", "/f/", "/r/")) and len(path) > 3


_CONSENT_CSS = (
    ":root{color-scheme:light dark}"
    "body{font:16px/1.45 -apple-system,system-ui,sans-serif;padding:24px;"
    "max-width:34rem;margin:0 auto}"
    "h1{font-size:1.15rem;margin:0 0 .75rem}"
    "p.ask{font-size:1.1rem;font-weight:600;margin:.1rem 0 .5rem}"
    "p.label{font-size:.75rem;letter-spacing:.06em;text-transform:uppercase;"
    "opacity:.6;margin:.9rem 0 .25rem}"
    "blockquote{margin:0 0 .9rem;padding:.7rem .9rem;border-left:4px solid "
    "#1a7f37;background:#8881;border-radius:.35rem;font-size:1.15rem;"
    "font-weight:500;white-space:pre-wrap;word-break:break-word}"
    "blockquote.cmd{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"
    "monospace;font-size:.95rem;font-weight:400}"
    "pre{background:#8881;padding:.75rem;border-radius:.5rem;"
    "white-space:pre-wrap;word-break:break-word;font-size:.9rem;"
    "margin:.75rem 0}"
    "button{font:inherit;padding:.7rem 1.1rem;border-radius:.6rem;"
    "border:1px solid #8886;background:#8881;margin:.35rem .5rem .35rem 0}"
    "button.go{background:#1a7f37;color:#fff;border-color:#1a7f37}"
    "button.no{background:#a40e26;color:#fff;border-color:#a40e26}"
    "input{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;"
    "border-radius:.5rem;border:1px solid #8886;background:transparent}"
    "label{display:block;margin:.75rem 0 .25rem;font-size:.9rem}"
    ".muted{opacity:.7;font-size:.9rem}"
    "form{display:inline-block}")


def _consent_page(title: str, body: str) -> bytes:
    import html as _h
    return ("<!doctype html><html lang=\"en\"><head>"
            "<meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,"
            "initial-scale=1\">"
            "<meta name=\"referrer\" content=\"no-referrer\">"
            "<meta name=\"robots\" content=\"noindex,nofollow\">"
            f"<title>{_h.escape(title)}</title>"
            f"<style>{_CONSENT_CSS}</style></head><body>"
            f"<h1>{_h.escape(title)}</h1>"
            f"<p class=\"muted\">solus {_h.escape(_releases.version())}</p>"
            # THE SHA IS FOR SUPPORT, NOT THE FIRST THING HE READS (#82): a
            # commit id on a consent page tells him nothing, so the version
            # is what shows and the build stays in the source for whoever
            # needs it.
            f"<!-- build {_h.escape(buildinfo.sha())} -->{body}"
            "<p class=\"muted\">This page works once.</p>"
            "</body></html>").encode()


# THE CARD'S OWN LINES, LAID OUT (#82). The summary keeps the lines the card
# was built with (consent._clean_lines), so the page reads that structure
# instead of inventing one: the ask, then the words in their own block, then
# the notes after them as muted text. It used to go into one <pre> with the
# summary already flattened, so the words he was approving ran straight into
# the standing-approval note.
_CARD_LABEL = re.compile(r"^exact (?:words|command)(?: \(.*\))?:$")


def _paragraphs(lines, e, ask: bool = False) -> str:
    """Lines as paragraphs: a blank line separates them, the first one is the
    ask when there is one, the rest are muted."""
    out: list = []
    buf: list = []

    def flush() -> None:
        if not buf:
            return
        text = " ".join(buf).strip()
        buf.clear()
        if not text:
            return
        cls = "ask" if (ask and not out) else "muted"
        out.append(f"<p class=\"{cls}\">{e(text)}</p>")

    for ln in lines:
        if str(ln).strip():
            buf.append(str(ln).strip())
        else:
            flush()
    flush()
    return "".join(out)


def _card_html(summary) -> str:
    """A gate's summary as the card it is: ask, words, notes."""
    import html as _h
    e = _h.escape
    lines = str(summary or "").replace("\r\n", "\n").split("\n")
    at = next((i for i, ln in enumerate(lines)
               if _CARD_LABEL.match(ln.strip())), None)
    if at is None:
        return _paragraphs(lines, e, ask=True)
    quoted: list = []
    i = at + 1
    while i < len(lines) and (lines[i] == ">"
                              or lines[i].startswith("> ")):
        quoted.append(lines[i][2:] if lines[i].startswith("> ") else "")
        i += 1
    words = "\n".join(quoted).strip("\n")
    out = _paragraphs(lines[:at], e, ask=True)
    if words.strip():
        # a command is bytes that will run, so it keeps a monospace face;
        # a message is prose he is about to send, so it does not.
        cls = " class=\"cmd\"" if "command" in lines[at].lower() else ""
        out += (f"<p class=\"label\">{e(lines[at].strip())}</p>"
                f"<blockquote{cls}>{e(words)}</blockquote>")
    return out + _paragraphs(lines[i:], e)


class AppAPI:
    def __init__(self, store, data_dir: str, on_message, on_approval=None,
                 on_control=None, on_tool=None, on_provider=None,
                 on_goal=None, on_mcp=None,
                 on_mcp_approve=None, on_approval_pending=None,
                 on_models=None,
                 on_diag=None,
                 on_session_resume=None, on_session_resumed=None, on_budget_change=None, on_side=None, on_model_config=None, on_provider_models=None,
                 on_secret=None, on_skill_rollback=None,
                 token: str | None = None, out_dir: str | None = None,
                 host: str = HOST, port: int = PORT, now=time.time,
                 dashboard: bool = False):
        # THE PAGE IS LOOPBACK ONLY (row 110): asked for on a bind another
        # machine can reach, the API refuses to be built at all rather than
        # quietly serving it there or quietly leaving it off.
        self.dashboard = bool(dashboard)
        self.host = host
        self._dashboard_bind_ok()
        self.store = store
        self.data_dir = data_dir
        # THE PAGE'S CODE CHECK IS INSTALLED HERE, ONCE (12-17): the gate
        # refuses to clear a needs_factor request without a verifier, so the
        # process that serves the page is the process that must be able to
        # check the code. It is the store's own verifier, not a flag a caller
        # passes.
        try:
            from . import consent as _cns_init
            from . import secondfactor as _sf_init
            _cns_init.set_factor_verifier(
                lambda code: _sf_init.verify(store, code))
        except Exception:              # noqa: BLE001 - never block the API
            pass
        self.out_dir = out_dir or os.path.join(data_dir, "out")
        self.in_dir = os.path.join(data_dir, "in")
        self.on_message = on_message
        self.on_approval = on_approval
        self.on_approval_pending = on_approval_pending
        self.on_models = on_models
        self.on_control = on_control
        self.reply_meta = None
        self.on_tool = on_tool
        self.on_provider = on_provider
        self.on_goal = on_goal
        self.on_mcp = on_mcp
        self.on_mcp_approve = on_mcp_approve
        self.on_diag = on_diag
        self.on_side = on_side
        self.on_model_config = on_model_config
        self.on_provider_models = on_provider_models
        self.on_session_resume = on_session_resume
        self.on_session_resumed = on_session_resumed
        self.on_budget_change = on_budget_change
        self.on_secret = on_secret          # a secret was saved from a link
        self.on_skill_rollback = on_skill_rollback   # undo one skill change
        self.token = token or load_token(data_dir)
        self.host = host
        self.port = port
        self._now = now
        self._fails: dict = {}          # peer ip -> (count, locked_until)
        # agent-to-agent gateway (solus/a2a.py, row 79). None unless
        # a2a.enabled is on: register() is the only place that builds it
        self.a2a = None
        self._server = None
        self._loop = None
        self._wake = None
        self._stopping = False
        for stmt in SCHEMA_SQL:
            self.store.db.execute(stmt)
        # backfill the index for history written before it existed
        self.store.db.execute(
            "INSERT INTO app_history_fts(app_history_fts) VALUES('rebuild')")
        self.store.db.commit()

    # ---- outbox ----

    def emit(self, type_: str, **fields) -> int:
        """Append an event and wake any open stream. Returns its seq.
        Safe to call from any thread. Text is scrubbed of internal ids."""
        if type_ not in EVENT_TYPES:
            raise ValueError(f"unknown event type {type_!r}")
        body = {k: v for k, v in fields.items() if v is not None}
        if type_ == "reply" and not (body.get("text") or "").strip() \
                and not any(body.get(k) for k in (
                    "files", "attachments", "file", "path", "name")):
            return 0                  # an empty bubble is never sent or kept
        if type_ == "tool_call" and "ok" in fields and fields["ok"] is None:
            body["ok"] = None         # a started event: ok:null until done
        body = _redact_deep(body)       # no secret leaves in any field
        if isinstance(body.get("text"), str):
            body["text"] = scrub_ids(body["text"])
        if type_ == "reply" and getattr(self, "reply_meta", None):
            try:
                for k, v in (self.reply_meta() or {}).items():
                    body.setdefault(k, scrub_ids(v) if isinstance(v, str)
                                    else v)
            except Exception:
                pass          # usage info never blocks a reply
        cur = self.store.db.execute(
            "INSERT INTO app_outbox(type, payload, ts) VALUES (?,?,?)",
            (type_, json.dumps(body, ensure_ascii=False), self._now()))
        seq = cur.lastrowid
        if type_ in HISTORY_TYPES:
            extra = {k: v for k, v in body.items() if k != "text"}
            self.store.db.execute(
                "INSERT INTO app_history(role, type, text, extra, ts)"
                " VALUES ('agent',?,?,?,?)",
                (type_, body.get("text"),
                 json.dumps(extra, ensure_ascii=False) if extra else None,
                 self._now()))
        self.store.db.execute(
            "DELETE FROM app_outbox WHERE seq <= ? AND type != 'boundary'",
            (seq - MAX_OUTBOX,))
        if type_ == "reasoning":
            self.store.db.execute(
                "DELETE FROM app_outbox WHERE type='reasoning' AND seq <= "
                "(SELECT seq FROM app_outbox WHERE type='reasoning' "
                "ORDER BY seq DESC LIMIT 1 OFFSET ?)", (MAX_REASONING,))
        self.store.db.commit()
        self._poke()
        return seq

    def store_dir(self) -> str:
        return self.data_dir

    def history_id_of(self, message_id) -> int | None:
        """History id of the owner's app message the agent knows by its
        negative origin id, so a reaction can name the bubble it is on."""
        return (self.__dict__.get("_origin_hist") or {}).get(message_id)

    def record_user(self, text: str, attachments=None) -> int:
        """Log an owner message for /v1/history (app or Telegram)."""
        extra = None
        if attachments:
            extra = json.dumps(
                {"attachments": [{"name": a.get("name"), "mime": a.get("mime")}
                                 for a in attachments]}, ensure_ascii=False)
        cur = self.store.db.execute(
            "INSERT INTO app_history(role, type, text, extra, ts)"
            " VALUES ('user','message',?,?,?)",
            (scrub_ids(text) if text else text, extra, self._now()))
        self.store.db.commit()
        return cur.lastrowid

    @staticmethod
    def _history_msg(r) -> dict:
        m = {"id": r[0], "role": r[1], "type": r[2], "ts": r[5]}
        if r[3] is not None:
            m["text"] = r[3]
        if r[4]:
            try:
                m.update(json.loads(r[4]))
            except ValueError:
                pass
        m["id"], m["role"], m["type"] = r[0], r[1], r[2]
        return m

    def history(self, before: int | None = None,
                limit: int = HISTORY_DEFAULT) -> dict:
        """One page of the chat, newest page first when before is None.
        Messages inside a page are oldest to newest. Page back by passing
        the page's oldest_id as before."""
        limit = max(1, min(int(limit), HISTORY_MAX))
        if before is None:
            rows = self.store.db.execute(
                "SELECT id, role, type, text, extra, ts FROM app_history"
                " ORDER BY id DESC LIMIT ?", (limit + 1,)).fetchall()
        else:
            rows = self.store.db.execute(
                "SELECT id, role, type, text, extra, ts FROM app_history"
                " WHERE id < ? ORDER BY id DESC LIMIT ?",
                (int(before), limit + 1)).fetchall()
        more = len(rows) > limit
        msgs = [self._history_msg(r) for r in rows[:limit][::-1]]
        return {"ok": True, "messages": msgs, "has_more": more,
                "oldest_id": msgs[0]["id"] if msgs else None,
                "last_seq": self.last_seq()}

    def search(self, q: str, before: int | None = None,
               limit: int = HISTORY_DEFAULT) -> dict:
        """Full-text search over the whole chat log, newest hit first.
        Every word must match (AND). Same stored, id-scrubbed text as
        /v1/history; page back by passing the page's oldest_id as before."""
        limit = max(1, min(int(limit), HISTORY_MAX))
        # THE SAME HELPER AS EVERY OTHER SEARCH (main 12-19), with this one's
        # own join kept: history search is AND, and turning it into OR would
        # answer with more than he asked for. What the helper gives it is
        # safety - an operator he types is a character rather than syntax, and
        # a hyphenated code becomes a phrase instead of a NOT.
        from . import ftsquery
        match = ftsquery.query(q, most=0, mode="and")
        if not match:
            raise _Bad(400, "missing q")
        sql = ("SELECT h.id, h.role, h.type, h.text, h.extra, h.ts"
               " FROM app_history_fts JOIN app_history h"
               " ON h.id = app_history_fts.rowid"
               " WHERE app_history_fts MATCH ?")
        args: list = [match]
        if before is not None:
            sql += " AND h.id < ?"
            args.append(int(before))
        sql += " ORDER BY h.id DESC LIMIT ?"
        args.append(limit + 1)
        rows = self.store.db.execute(sql, args).fetchall()
        more = len(rows) > limit
        msgs = [self._history_msg(r) for r in rows[:limit]]
        return {"ok": True, "q": q, "messages": msgs, "has_more": more,
                "oldest_id": msgs[-1]["id"] if msgs else None}

    def last_seq(self) -> int:
        r = self.store.db.execute(
            "SELECT COALESCE(MAX(seq),0) FROM app_outbox").fetchone()
        return int(r[0])

    _RAW = "SELECT id, role, type, text, extra, ts FROM app_history"

    def delete_history(self, msg_id: int) -> dict:
        """Remove one message. The removed row comes back so the app can
        offer undo (POST /v1/history/restore). The search index follows
        through the delete trigger."""
        rows = self.store.db.execute(
            self._RAW + " WHERE id = ?", (int(msg_id),)).fetchall()
        if not rows:
            raise _Bad(404, "no such message")
        self.store.db.execute("DELETE FROM app_history WHERE id = ?",
                              (int(msg_id),))
        self.store.db.commit()
        return {"ok": True, "removed": [self._history_msg(r) for r in rows]}

    def delete_history_day(self, day: str) -> dict:
        """Remove every message of one local day (YYYY-MM-DD)."""
        import datetime as _dt
        try:
            naive = _dt.datetime.strptime(day, "%Y-%m-%d")
        except Exception:
            raise _Bad(400, "bad day, use YYYY-MM-DD")
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(getattr(self, "tz", None) or "Asia/Calcutta")
        except Exception:
            # no tz database on this box (minimal image): the process's own
            # local zone
            tz = naive.astimezone().tzinfo
        d0 = naive.replace(tzinfo=tz)
        lo = d0.timestamp()
        hi = (d0 + _dt.timedelta(days=1)).timestamp()
        rows = self.store.db.execute(
            self._RAW + " WHERE ts >= ? AND ts < ? ORDER BY id",
            (lo, hi)).fetchall()
        self.store.db.execute(
            "DELETE FROM app_history WHERE ts >= ? AND ts < ?", (lo, hi))
        self.store.db.commit()
        return {"ok": True, "removed": [self._history_msg(r) for r in rows]}

    def restore_history(self, msgs) -> dict:
        """Put back messages a delete returned, with their old ids, so the
        order is unchanged. Rows whose id exists again are skipped."""
        if not isinstance(msgs, list) or len(msgs) > 2000:
            raise _Bad(400, "messages must be a list")
        n = 0
        for m in msgs:
            if not isinstance(m, dict):
                raise _Bad(400, "bad message")
            try:
                mid, ts = int(m["id"]), float(m["ts"])
                role, typ = str(m["role"]), str(m["type"])
            except (KeyError, ValueError, TypeError):
                raise _Bad(400, "bad message")
            if role not in ("user", "agent") or typ not in (
                    "message",) + HISTORY_TYPES:
                raise _Bad(400, "bad message")
            extra = {k: v for k, v in m.items()
                     if k not in ("id", "role", "type", "ts", "text")}
            cur = self.store.db.execute(
                "INSERT OR IGNORE INTO app_history(id, role, type, text,"
                " extra, ts) VALUES (?,?,?,?,?,?)",
                (mid, role, typ, m.get("text"),
                 json.dumps(extra, ensure_ascii=False) if extra else None,
                 ts))
            n += cur.rowcount
        self.store.db.commit()
        return {"ok": True, "restored": n}

    def clear_history(self) -> None:
        self.store.db.execute("DELETE FROM app_history")
        self.store.db.commit()

    def _reload_chat_log(self, live: str = "chat") -> None:
        """After a session resume the app's history screen must show the
        resumed chat: app_history is rebuilt from the live store session
        (same scrubbed text rule as record_user/emit)."""
        rows = self.store.db.execute(
            "SELECT role, content, ts FROM (SELECT * FROM messages"
            " WHERE session=? ORDER BY id DESC LIMIT 2000) ORDER BY id",
            (live,)).fetchall()
        with self.store.db:
            self.store.db.execute("DELETE FROM app_history")
            for r in rows:
                role, content, ts = r[0], r[1], r[2]
                if not isinstance(content, str):
                    try:     # vision turns store a JSON parts list
                        content = " ".join(
                            part.get("text", "") for part in
                            json.loads(content)
                            if isinstance(part, dict)
                            and part.get("type") == "text")
                    except (ValueError, AttributeError):
                        continue
                if not content.strip():
                    continue
                if role == "user":
                    self.store.db.execute(
                        "INSERT INTO app_history(role, type, text, extra,"
                        " ts) VALUES ('user','message',?,NULL,?)",
                        (scrub_ids(content), ts))
                elif role == "assistant":
                    self.store.db.execute(
                        "INSERT INTO app_history(role, type, text, extra,"
                        " ts) VALUES ('agent','reply',?,NULL,?)",
                        (scrub_ids(content), ts))

    def _poke(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._set_wake()
        else:
            loop.call_soon_threadsafe(self._set_wake)

    def _set_wake(self) -> None:
        ev = self._wake
        self._wake = asyncio.Event()
        if ev is not None:
            ev.set()

    def events_since(self, since: int, limit: int = 500) -> list:
        rows = self.store.db.execute(
            "SELECT seq, type, payload, ts FROM app_outbox WHERE seq > ? "
            "ORDER BY seq LIMIT ?", (int(since), limit)).fetchall()
        out = []
        for r in rows:
            ev = {"seq": r[0], "type": r[1]}
            try:
                ev.update(json.loads(r[2]))
            except ValueError:
                pass
            ev["seq"], ev["type"] = r[0], r[1]
            ev["ts"] = float(r[3] or 0)       # when the event was queued
            out.append(ev)
        return out

    # ---- lifecycle ----

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        os.makedirs(self.in_dir, exist_ok=True)
        os.makedirs(self.out_dir, exist_ok=True)
        self._dashboard_bind_ok()        # the host may have moved since init
        self._server = await asyncio.start_server(
            self._client, self.host, self.port)
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]

    async def serve(self) -> None:
        """Run until cancelled or stop() (fits the agent's loop list)."""
        if self._server is None:
            await self.start()
        try:
            while not self._stopping:
                await asyncio.sleep(0.5)
        finally:
            await self.stop()

    async def stop(self) -> None:
        self._stopping = True
        if self._server is not None:
            self._server.close()
            self._set_wake()
            self._server = None

    # ---- the read-only page (row 110) ----

    def _dashboard_bind_ok(self) -> None:
        """Refuse to offer the page on a bind another machine can reach."""
        if self.dashboard and not _loopback_host(self.host):
            raise ValueError(
                f"the dashboard is loopback only; refusing to serve it on "
                f"{self.host!r}. Bind the app API to 127.0.0.1 or turn "
                f"services.app_dashboard off.")

    async def _endpoint(self, target: str) -> dict:
        """One GET route's own JSON answer, read through _route itself, so
        the page cannot hold a figure the route would not have given."""
        cap = _Capture()
        await self._route("GET", urlsplit(target), {}, b"", cap)
        _head, _, data = bytes(cap.buf).partition(b"\r\n\r\n")
        return json.loads(data)

    async def _dashboard(self, method, headers, writer, peer) -> None:
        # Loopback only, at the door too: a peer that is not this machine,
        # or a request a proxy forwarded, is refused before the token is
        # even read.
        if not _loopback_host(peer) or any(h in headers for h in _FORWARDED):
            raise _Bad(403, "the dashboard is loopback only")
        # The same token as every route, nothing new. A browser cannot send
        # a bearer header on a page load, so here (and only here) the token
        # may also come as the password of HTTP basic auth; it goes through
        # the same check and the same lockout.
        auth = headers.get("authorization", "")
        if auth[:6].lower() == "basic ":
            try:
                pw = base64.b64decode(auth[6:].strip()).decode().split(":", 1)
                auth = "Bearer " + (pw[1] if len(pw) == 2 else "")
            except (ValueError, UnicodeDecodeError):
                auth = "Bearer "
        try:
            self._auth(peer, auth)
        except _Bad as e:
            if e.status != 401:
                raise
            return await self._send(
                writer, 401, "text/plain; charset=utf-8", b"bad token\n",
                'WWW-Authenticate: Basic realm="solus", charset="UTF-8"\r\n')
        # Nothing on this page writes: any method but GET is refused here,
        # before anything is read, and the page has no form and no script.
        if method != "GET":
            return await self._send(
                writer, 405, "text/plain; charset=utf-8",
                b"the dashboard is read-only\n", "Allow: GET\r\n")
        page = await self._dashboard_page()
        await self._send(writer, 200, "text/html; charset=utf-8", page,
                         "Referrer-Policy: no-referrer\r\n"
                         "X-Frame-Options: DENY\r\n"
                         "Content-Security-Policy: default-src 'none'; "
                         "style-src 'unsafe-inline'; form-action 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'\r\n")

    async def _dashboard_page(self) -> bytes:
        """The page. Each figure is drawn with the route it came from
        (data-src) and where in that route's answer it sits (data-path), so a
        test can read the route and compare, and a reader can check by hand.
        Nothing here queries the store."""
        import html as _h
        e = _h.escape

        def val(src, path, v, cut=0):
            s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            more = ""
            if cut and len(s) > cut:
                s, more = s[:cut], " <span class=\"muted\">[cut]</span>"
            flag = ' data-cut="1"' if more else ""
            return (f"<span data-src=\"{e(src)}\" data-path=\"{e(path)}\""
                    f"{flag}>{e(s)}</span>{more}")

        def table(heads, rows):
            if not rows:
                return "<p class=\"muted\">nothing yet</p>"
            return ("<table><tr>" + "".join(f"<th>{e(x)}</th>" for x in heads)
                    + "</tr>" + "".join("<tr>" + "".join(
                        f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
                    + "</table>")

        parts = []

        async def section(title, src, draw):
            try:
                data = await self._endpoint(src)
            except Exception as exc:      # noqa: BLE001 - said, not hidden
                parts.append(f"<h2>{e(title)}</h2><p>could not read {e(src)}: "
                             f"{e(type(exc).__name__)}</p>")
                return None
            parts.append(f"<h2>{e(title)}</h2>"
                         f"<p class=\"muted\">from {e(src)}</p>" + draw(data))
            return data

        def draw_health(d, src="/v1/health"):
            keys = sorted(k for k, v in d.items()
                          if v is None or isinstance(v, (str, int, float)))
            rows = [[e(k), val(src, k, d[k])] for k in keys]
            rest = sorted(set(d) - set(keys))
            note = (f"<p class=\"muted\">not drawn here: {e(', '.join(rest))}"
                    "</p>") if rest else ""
            return table(("field", "value"), rows) + note

        usrc = f"/v1/usage?days={DASHBOARD_USAGE_DAYS}"

        def draw_usage(d, src=usrc):
            out = "<h3>Today</h3>" + table(
                ("calls", "prompt", "completion", "tokens", "cost (USD)"),
                [[val(src, f"today.{k}", (d.get("today") or {}).get(k))
                  for k in ("calls", "prompt", "completion", "tokens",
                            "cost")]])
            out += table(("budget usd", "budget tokens", "paused",
                          "unpriced calls", "estimated calls"),
                         [[val(src, "budget.usd",
                               (d.get("budget") or {}).get("usd")),
                           val(src, "budget.tokens",
                               (d.get("budget") or {}).get("tokens")),
                           val(src, "paused", d.get("paused")),
                           val(src, "unpriced_calls", d.get("unpriced_calls")),
                           val(src, "estimated_calls",
                               d.get("estimated_calls"))]])
            for i, w in enumerate(d.get("warnings") or []):
                out += f"<p>{val(src, f'warnings.{i}', w)}</p>"
            out += "<h3>By day</h3>" + table(
                ("day", "calls", "tokens", "cost (USD)"),
                [[val(src, f"by_day.{i}.{k}", r.get(k))
                  for k in ("day", "calls", "tokens", "cost")]
                 for i, r in enumerate(d.get("by_day") or [])])
            out += "<h3>By provider</h3>" + table(
                ("provider", "calls", "tokens", "cost (USD)"),
                [[val(src, f"by_provider.{i}.{k}", r.get(k))
                  for k in ("provider", "calls", "tokens", "cost")]
                 for i, r in enumerate(d.get("by_provider") or [])])
            return out

        hsrc = f"/v1/history?limit={DASHBOARD_HISTORY}"

        def draw_history(d, src=hsrc):
            msgs = d.get("messages") or []
            return table(("id", "who", "type", "ts", "text"), [
                [val(src, f"messages.{i}.{k}", m.get(k))
                 for k in ("id", "role", "type", "ts")]
                + [val(src, f"messages.{i}.text", m.get("text") or "", 400)]
                for i, m in enumerate(msgs)]) + (
                f"<p class=\"muted\">last event seq "
                f"{val(src, 'last_seq', d.get('last_seq'))}</p>")

        await section("Health", "/v1/health", draw_health)
        await section(f"Spend, last {DASHBOARD_USAGE_DAYS} days", usrc,
                      draw_usage)
        hist = await section("Recent conversation", hsrc, draw_history)
        # The tool runs come from the same replay /v1/events streams: the
        # route's own events_since, from a point the history answer gave.
        if hist is not None:
            since = max(0, int(hist.get("last_seq") or 0) - DASHBOARD_EVENTS)
            esrc = f"/v1/events?since={since}"
            runs = [ev for ev in self.events_since(since, DASHBOARD_EVENTS)
                    if ev.get("type") == "tool_call"]
            parts.append(
                "<h2>Recent tool runs</h2>"
                f"<p class=\"muted\">from {e(esrc)}, tool_call events among "
                f"the last {DASHBOARD_EVENTS}</p>" + table(
                    ("seq", "tool", "ok", "ts"),
                    [[val(esrc, f"seq={ev['seq']}.{k}", ev.get(k))
                      for k in ("seq", "name", "ok", "ts")]
                     for ev in reversed(runs)]))
        return ("<!doctype html><html lang=\"en\"><head>"
                "<meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width,"
                "initial-scale=1\">"
                "<meta name=\"referrer\" content=\"no-referrer\">"
                "<meta name=\"robots\" content=\"noindex,nofollow\">"
                "<title>solus</title>"
                f"<style>{_CONSENT_CSS}body{{max-width:60rem}}"
                "table{border-collapse:collapse;margin:.5rem 0}"
                "td,th{border:1px solid #8884;padding:.25rem .5rem;"
                "text-align:left;vertical-align:top;font-size:.9rem}</style>"
                "</head><body><h1>solus</h1>"
                "<p class=\"muted\">Read-only. Every figure is the answer of "
                "the route named above it.</p>"
                + "".join(parts) + "</body></html>").encode()

    # ---- auth ----

    def _locked(self, peer: str) -> bool:
        _, until = self._fails.get(peer, (0, 0.0))
        return until > self._now()

    def _auth(self, peer: str, header: str) -> None:
        got = header[7:].strip() if header[:7].lower() == "bearer " else ""
        # the right token always gets in and clears the count: the lockout
        # is for guessers, never for the app's own boot-time calls
        if hmac.compare_digest(got.encode(), self.token.encode()):
            self._fails.pop(peer, None)
            return
        if self._locked(peer):
            raise _Bad(429, "locked out, try later")
        if not got:
            raise _Bad(401, "bad token")   # no token sent is not a guess
        n, until = self._fails.get(peer, (0, 0.0))
        if until and until <= self._now():
            n = 0                       # an expired lockout starts fresh
        n += 1
        until = self._now() + LOCK_SECONDS if n >= LOCK_TRIES else 0.0
        self._fails[peer] = (n, until)
        raise _Bad(401, "bad token")

    # ---- http ----

    async def _client(self, reader, writer) -> None:
        peer = (writer.get_extra_info("peername") or ("?",))[0]
        try:
            try:
                method, target, headers, body = await asyncio.wait_for(
                    self._read_request(reader), 30)
            except asyncio.TimeoutError:
                raise _Bad(408, "timeout")
            url = urlsplit(target)
            if _consent_path(url.path):
                # A one-time consent link carries its own credential and is
                # opened from a browser, so it is answered before the app's
                # bearer token and before the browser-origin refusal. Nothing
                # else skips auth; the page checks the origin itself.
                return await self._consent(method, url, headers, body,
                                           writer, peer)
            if url.path.startswith(filelinks.PREFIX):
                # A DOWNLOAD LINK CARRIES ITS OWN CREDENTIAL TOO (12-16): a
                # tap from a chat opens a browser, which cannot send the
                # bearer token, so the token in the path is the credential.
                # It names one file, it expires, and only its hash is stored.
                return await self._download_link(method, url, writer)
            if "origin" in headers:
                raise _Bad(403, "browser origin refused")
            if self.a2a is not None and (
                    url.path == self.a2a.path
                    or url.path.startswith(self.a2a.path + "/")):
                # A PEER IS NOT THE OWNER (row 79): it never holds the app's
                # token, so its own pinned key is checked by the gateway, from
                # the headers, before its body is parsed. Only reached when
                # a2a.enabled is on; off, the path falls through to the
                # owner's token like any unknown route.
                return await self._a2a(method, url, headers, body, writer)
            if self.dashboard and url.path == "/dashboard":
                return await self._dashboard(method, headers, writer, peer)
            self._auth(peer, headers.get("authorization", ""))
            await self._route(method, url, headers, body, writer)
        except _Bad as e:
            try:
                await self._json(writer, e.status,
                                 {"ok": False, "error": e.msg})
            except Exception:
                pass
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            try:
                await self._json(writer, 500,
                                 {"ok": False, "error": "internal error"})
            except Exception:
                pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _read_request(self, reader):
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await reader.read(4096)
            if not chunk:
                raise ConnectionError("closed")
            head += chunk
            if b"\r\n\r\n" not in head and len(head) > MAX_HEADER:
                raise _Bad(400, "headers too large")
        raw, _, rest = head.partition(b"\r\n\r\n")
        lines = raw.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            raise _Bad(400, "bad request line")
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        try:
            n = int(headers.get("content-length", "0") or 0)
        except ValueError:
            raise _Bad(400, "bad content-length")
        if n < 0 or n > MAX_BODY:
            raise _Bad(413, "too large")
        while len(rest) < n:
            chunk = await reader.read(min(65536, n - len(rest)))
            if not chunk:
                raise ConnectionError("closed")
            rest += chunk
        return parts[0].upper(), parts[1], headers, rest[:n]

    async def _json(self, writer, status: int, obj) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        await self._send(writer, status, "application/json", data)

    async def _send(self, writer, status: int, ctype: str, data: bytes,
                    extra: str = "") -> None:
        head = (f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n"
                f"Content-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
                f"Cache-Control: no-store\r\nConnection: close\r\n"
                f"{extra}\r\n")
        writer.write(head.encode() + data)
        await writer.drain()

    async def _html(self, writer, status: int, data: bytes) -> None:
        await self._send(writer, status, "text/html; charset=utf-8", data,
                         "Referrer-Policy: no-referrer\r\n"
                         "X-Frame-Options: DENY\r\n"
                         "Content-Security-Policy: default-src 'none'; "
                         "style-src 'unsafe-inline'; form-action 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'\r\n")

    def _origin_ok(self, headers, base: str) -> bool:
        """A form POST from another site is refused. A browser that sends
        no Origin (curl, an old client) is allowed through: the token is
        still the credential, and requiring an origin would break the
        owner answering from a terminal."""
        origin = (headers.get("origin") or "").rstrip("/")
        if not origin:
            return True
        if base and origin == base:
            return True
        return origin in (f"http://{self.host}:{self.port}",
                          f"http://localhost:{self.port}")

    def _consent_form(self, gate: dict) -> bytes:
        import html as _h
        e = _h.escape
        if gate.get("kind") == "factor_enrol":
            from . import secondfactor as _sf
            try:
                _uri = _sf.enrol()
            except Exception as exc:       # noqa: BLE001 - say it plainly
                return _consent_page(
                    "The authenticator could not be set up",
                    f"<p>{e(str(exc)[:200])}</p>")
            body = ("<p>Add this to your authenticator app (Google "
                    "Authenticator, Aegis, 1Password, anything that reads "
                    "otpauth):</p>"
                    f"<pre>{e(_uri)}</pre>"
                    "<p class=\"muted\">This page shows the seed once per "
                    "link and it is never in the chat. Opening a fresh link "
                    "shows the same seed again, which is how you recover it if "
                    "this page is lost. Nothing here ever shows a code.</p>"
                    "<form method=\"post\"><input type=\"hidden\" "
                    "name=\"done\" value=\"1\"><button class=\"go\" "
                    "type=\"submit\">I have added it</button></form>")
            return _consent_page("Set up the authenticator", body)
        if gate.get("kind") == "reveal":
            # NOTHING IS SHOWN ON A GET (issue 100). Chat apps fetch a link
            # to draw its preview, and a page that revealed on GET would be
            # spent by the preview before he ever saw it. The value comes
            # back only from the POST this button sends.
            mins = max(0, int((float(gate.get("expires_at") or 0)
                               - time.time()) // 60))
            body = ("<p>Solus made a new password for <b>"
                    f"{e(str(gate.get('secret_name') or ''))}</b>. It is "
                    "already saved in Solus.</p>"
                    "<p class=\"muted\">Press the button to see it. It is "
                    "shown once: after that, or after "
                    f"{mins} min, this link shows nothing.</p>"
                    "<form method=\"post\"><input type=\"hidden\" "
                    "name=\"show\" value=\"1\"><button class=\"go\" "
                    "type=\"submit\">Show the password</button></form>")
            return _consent_page("Your new password", body)
        if gate.get("kind") == "secret":
            hosts = ", ".join(gate.get("hosts") or [])
            body = ("<p>Save the secret <b>"
                    f"{e(str(gate.get('secret_name') or ''))}</b> for "
                    f"{e(hosts) or 'the hosts you list'}.</p>"
                    "<p class=\"muted\">It goes straight into Solus's "
                    "secret store and is only filled on those hosts. It "
                    "never appears in the chat, the model's context or a "
                    "log.</p>"
                    "<form method=\"post\" autocomplete=\"off\">"
                    "<label for=\"value\">The secret</label>"
                    "<input id=\"value\" name=\"value\" "
                    "type=\"password\" autocomplete=\"new-password\" "
                    "autocapitalize=\"off\" spellcheck=\"false\" required>"
                    "<label for=\"hosts\">Hosts (comma separated)</label>"
                    f"<input id=\"hosts\" name=\"hosts\" value=\"{e(hosts)}\" "
                    "autocapitalize=\"off\" spellcheck=\"false\">"
                    "<p><button class=\"go\" type=\"submit\">Save"
                    "</button></p></form>")
            return _consent_page("Save a secret", body)
        mins = max(0, int((float(gate.get("expires_at") or 0)
                           - time.time()) // 60))
        from . import consent as _cv
        if _cv.is_vault_use(gate) and not gate.get("needs_factor"):
            # A SAVED ITEM ON A SITE IT IS NOT SAVED FOR (issue 100, piece
            # 1). Same gate, same page, three answers: once, always, no.
            name = e(str(gate.get("secret_name") or ""))
            where = e(_cv.vault_origin(gate))
            body = (_card_html(gate.get("summary")) +
                    f"<p>Let Solus fill <b>{name}</b> on <b>{where}</b>?</p>"
                    "<p class=\"muted\">Allow once lets this one fill "
                    "through and remembers nothing. Always allow adds "
                    f"{where} to {name} until you ask Solus to revoke it. "
                    f"Expires in {mins} min · one use</p>"
                    "<form method=\"post\"><input type=\"hidden\" "
                    "name=\"decision\" value=\"approve\"><input "
                    "type=\"hidden\" name=\"choice\" value=\"once\">"
                    "<button class=\"go\" type=\"submit\">Allow once"
                    "</button></form>"
                    "<form method=\"post\"><input type=\"hidden\" "
                    "name=\"decision\" value=\"approve\"><input "
                    "type=\"hidden\" name=\"choice\" value=\"always\">"
                    "<button type=\"submit\">Always allow</button></form>"
                    "<form method=\"post\"><input type=\"hidden\" "
                    "name=\"decision\" value=\"deny\"><button "
                    "class=\"no\" type=\"submit\">Deny</button></form>")
            return _consent_page("Use a saved item on another site?", body)
        _code_field = ""
        if gate.get("needs_factor"):
            # A TAP IS NOT ENOUGH FOR THIS ONE (row 56). The code comes from
            # his authenticator, which is a device this conversation cannot
            # reach, so the page that asks for it is the page that clears it.
            _code_field = (
                "<label for=\"code\">Code from your authenticator</label>"
                "<input id=\"code\" name=\"code\" inputmode=\"numeric\" "
                "autocomplete=\"one-time-code\" pattern=\"[0-9]*\" "
                "maxlength=\"6\" required autofocus>"
                "<p class=\"muted\">This action cannot be undone, so it "
                "needs the code as well as the tap.</p>")
        body = (_card_html(gate.get("summary")) +
                "<p class=\"muted\">risk: "
                f"{e(str(gate.get('risk') or 'high'))} · expires in {mins} "
                "min · one use</p>"
                "<form method=\"post\"><input type=\"hidden\" "
                "name=\"decision\" value=\"approve\">" + _code_field +
                "<button class=\"go\" "
                "type=\"submit\">Approve</button></form>"
                "<form method=\"post\"><input type=\"hidden\" "
                "name=\"decision\" value=\"deny\"><button class=\"no\" "
                "type=\"submit\">Deny</button></form>")
        return _consent_page("Approve this?", body)

    async def _consent(self, method, url, headers, body, writer, peer):
        """Answer a one-time link: approve/deny a risky action, or take a
        secret the owner typed. The token in the path is the credential."""
        from . import consent
        if url.path.startswith("/c/"):
            kind = "approve"
        elif url.path.startswith("/f/"):
            kind = "factor_enrol"
        elif url.path.startswith("/r/"):
            kind = "reveal"
        else:
            kind = "secret"
        parts = url.path.split("/", 2)
        token = unquote(parts[2]) if len(parts) == 3 else ""
        gate = consent.by_token(token) if token else None
        if gate is not None and gate.get("kind") != kind:
            gate = None
        if method == "GET":
            if gate is None:
                return await self._html(writer, 404, _consent_page(
                    "This link is not valid",
                    "<p>The link is wrong, or it has already been used."
                    "</p>"))
            if gate.get("state") != "open":
                return await self._html(writer, 200, _consent_page(
                    "Already answered",
                    "<p>This request was "
                    f"<b>{gate.get('state')}</b>. Nothing more to do "
                    "here.</p>"))
            return await self._html(writer, 200, self._consent_form(gate))
        if method != "POST":
            raise _Bad(405, "method not allowed")
        if not self._origin_ok(headers, consent.base_url()):
            raise _Bad(403, "cross-site request refused")
        form = parse_qs(body.decode("utf-8", "replace"),
                        keep_blank_values=True)
        if kind == "reveal":
            import html as _hr
            r = consent.reveal(token, consent.Principal.link())
            out = str(r.get("outcome") or "")
            name = _hr.escape(str(r.get("name") or ""))
            if out == "shown":
                val = _hr.escape(str(r.get("value") or ""))
                return await self._html(writer, 200, _consent_page(
                    "Your new password",
                    f"<p>The new password for <b>{name}</b>:</p>"
                    f"<pre>{val}</pre>"
                    "<p class=\"muted\">This is the only time it is "
                    f"shown. It is saved in Solus under <b>{name}</b>, so "
                    "Solus can fill it for you on its site; you do not need "
                    "to keep a copy unless you want one.</p>"))
            if out == "unknown":
                return await self._html(writer, 404, _consent_page(
                    "This link is not valid",
                    "<p>The link is wrong, or it has already been used."
                    "</p>"))
            if out == "stale":
                return await self._html(writer, 200, _consent_page(
                    "This password changed again",
                    f"<p>The password for <b>{name}</b> was changed after "
                    "this link was made, so this link shows nothing. Ask "
                    "Solus for a new link.</p>"))
            return await self._html(writer, 200, _consent_page(
                "Nothing to show",
                "<p>This link was already used, or it ran out of time. "
                "Ask Solus for a new link.</p>"))
        if kind == "factor_enrol":
            r = consent.resolve(token, True, consent.Principal.link())
            return await self._html(writer, 200, _consent_page(
                "Authenticator saved",
                "<p>Saved. The next delete that cannot be undone will ask for "
                "a code from this authenticator.</p>"))
        if kind == "approve":
            # THE CODE GOES WITH THE DECISION (12-17). It used to be checked
            # here, before resolve, so this handler was the only place the
            # rule lived; resolve now owns it and this passes the code
            # through. A wrong one does not spend the gate: he gets the form
            # back with the reason, because a single typo must not cost him
            # the action.
            decision = (form.get("decision") or [""])[0]
            choice = (form.get("choice") or ["once"])[0]
            reason = (form.get("reason") or [""])[0][:300]
            code = (form.get("code") or [""])[0]
            r = consent.resolve(token, decision, consent.Principal.link(),
                                reason=reason, choice=choice, code=code)
            out = str(r.get("outcome") or "")
            if out in ("code_refused", "needs_factor"):
                import html as _hh
                why = str(r.get("why") or "that answer is not enough")
                body = (f"<p>{_hh.escape(why)}. Nothing was approved.</p>")
                if out == "code_refused" and gate is not None:
                    body += self._consent_form(gate).decode("utf-8",
                                                            "replace")
                return await self._html(writer, 200, _consent_page(
                    "That code did not work" if out == "code_refused"
                    else "This one needs its own page", body))
            g = r.get("gate") or {}
            if out in ("approved", "denied") and g.get("card") \
                    and self.on_approval is not None:
                try:
                    res = self.on_approval(
                        str(g["card"]), out == "approved",
                        "once" if out == "approved" else "deny",
                        reason or None, via="page")
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:          # noqa: BLE001 - the decision is
                    pass                       # recorded; never lose the page
            if consent.is_vault_use(g) and out in ("approved", "denied"):
                import html as _hv
                vname = _hv.escape(str(g.get("secret_name") or ""))
                vwhere = _hv.escape(consent.vault_origin(g))
                if out == "denied":
                    return await self._html(writer, 200, _consent_page(
                        "Denied",
                        f"<p>{vname} will not be filled on {vwhere}. "
                        "Nothing was typed.</p>"))
                if str(g.get("choice") or "") == "always":
                    if not r.get("granted", True):
                        return await self._html(writer, 200, _consent_page(
                            "Not allowed",
                            f"<p>{vname} could not be allowed on {vwhere} "
                            "(it may have been deleted). Nothing was "
                            "typed.</p>"))
                    return await self._html(writer, 200, _consent_page(
                        "Always allowed",
                        f"<p>Always allowed: {vname} on {vwhere}. You can "
                        "ask Solus to revoke it any time.</p>"))
                return await self._html(writer, 200, _consent_page(
                    "Allowed once",
                    f"<p>Allowed once: {vname} on {vwhere}. Ask Solus to "
                    "fill it again; after that one fill it asks again.</p>"))
            if out == "approved":
                return await self._html(writer, 200, _consent_page(
                    "Approved",
                    "<p>Done. Solus will run that one action now.</p>"))
            if out == "denied":
                return await self._html(writer, 200, _consent_page(
                    "Denied",
                    "<p>Nothing will run.</p>"))
            if out == "unknown":
                return await self._html(writer, 404, _consent_page(
                    "This link is not valid",
                    "<p>The link is wrong, or it has already been used."
                    "</p>"))
            return await self._html(writer, 200, _consent_page(
                "Nothing left to answer",
                "<p>This request was already answered, or it ran out of "
                "time and was closed. Nothing ran.</p>"))
        value = (form.get("value") or [""])[0]
        hosts = [h for h in re.split(r"[,\s]+",
                                     (form.get("hosts") or [""])[0])
                 if h]
        if not value:
            return await self._html(writer, 400, _consent_page(
                "Nothing entered", "<p>Go back and type the secret.</p>"))
        if len(value) > 8000:
            return await self._html(writer, 413, _consent_page(
                "Too long", "<p>That value is too long to store.</p>"))
        r = consent.submit_secret(token, value, hosts,
                                  consent.Principal.link())
        out = str(r.get("outcome") or "")
        if out == "saved":
            name = str(r.get("name") or "")
            if self.on_secret is not None:
                try:
                    res = self.on_secret(name)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:          # noqa: BLE001
                    pass
            return await self._html(writer, 200, _consent_page(
                "Saved",
                f"<p>Solus has <b>{name}</b> and will use it where you "
                "allowed. The value never went through the chat.</p>"))
        if out == "refused":
            import html as _h
            why = str(r.get("why") or "the value was refused")
            return await self._html(writer, 400, _consent_page(
                "Not saved",
                f"<p>{_h.escape(why)}. Ask Solus for a new link.</p>"))
        if out == "unknown":
            return await self._html(writer, 404, _consent_page(
                "This link is not valid",
                "<p>The link is wrong, or it has already been used.</p>"))
        return await self._html(writer, 200, _consent_page(
            "Nothing left to answer",
            "<p>This link was already used, or it ran out of time.</p>"))

    def _parse_json(self, body: bytes) -> dict:
        try:
            obj = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            raise _Bad(400, "bad json")
        if not isinstance(obj, dict):
            raise _Bad(400, "json object expected")
        return obj

    async def _route(self, method, url, headers, body, writer) -> None:
        path = url.path
        if path == "/v1/health" and method == "GET":
            extra = {}
            _status_err = ""
            if self.on_control is not None:
                try:
                    r = self.on_control("status")
                    extra = (await r if asyncio.iscoroutine(r) else r) or {}
                except Exception as e:      # noqa: BLE001 - said, not hidden
                    # A STATUS THAT CANNOT FAIL IS NOT A CHECK (main 12-16).
                    # Acceptance reads this to decide whether the box is
                    # healthy; swallowing the control call's failure returned
                    # ok: True with the daemon's contribution simply missing,
                    # which reads as "nothing more to report" rather than "I
                    # could not ask". The payload now says which it is.
                    extra = {}
                    _status_err = f"{type(e).__name__}: {e}"[:200]
            # A STATUS THAT CANNOT FAIL IS NOT A CHECK (12-19, the other
            # half): ok was hardcoded True here, so a box whose control plane
            # was dead answered "ok" and only whispered "partial" underneath -
            # and the install check's readiness wait reads this ok, so such a
            # box reported ready after 0.0s. The answer is derived now: the
            # control call is the thing being asked, and a control call that
            # raises is not a healthy box. A build with no control hook to ask
            # (tests, embedded) keeps ok True and says so with no_status.
            body = {"ok": not _status_err, "version": VERSION,
                    "build": buildinfo.sha(), **extra}
            if _status_err:
                body["partial"] = True
                body["status_error"] = _status_err
                body["why"] = ("the control plane did not answer, so this is "
                               "the app process only and not a working box")
            elif self.on_control is None:
                body["no_status"] = True
            return await self._json(writer, 200, body)
        if path == "/v1/usage" and method == "GET":
            from . import usage
            try:
                days = int(parse_qs(url.query).get("days", ["7"])[0])
            except ValueError:
                raise _Bad(400, "bad days")
            return await self._json(writer, 200, usage.summary(self.store, days))
        if path == "/v1/usage/budget" and method in ("GET", "POST"):
            from . import usage
            if method == "POST":
                d = self._parse_json(body)
                try:
                    usage.set_budget(self.store, d.get("usd"), d.get("tokens"))
                except ValueError as e:
                    raise _Bad(400, str(e))
                if self.on_budget_change is not None:
                    self.on_budget_change()
            return await self._json(writer, 200, {
                "budget": usage.get_budget(self.store),
                "paused": usage.over_budget(self.store)})
        if path in ("/v1/status", "/v1/doctor", "/v1/diagnostics") \
                and method == "GET":
            if self.on_diag is None:
                raise _Bad(404, "diagnostics not available")
            r = self.on_diag(path[len("/v1/"):])
            if asyncio.iscoroutine(r):
                r = await r
            return await self._json(writer, 200, r)
        if path == "/v1/message" and method == "POST":
            return await self._message(writer, self._parse_json(body))
        if path == "/v1/approval/pending" and method == "GET":
            return await self._approval_pending(writer)
        if path == "/v1/approval" and method == "POST":
            return await self._approval(writer, self._parse_json(body))
        if path == "/v1/events" and method == "GET":
            q = parse_qs(url.query)
            raw = (q.get("since") or [headers.get("last-event-id", "0")])[0]
            try:
                since = max(0, int(raw))
            except ValueError:
                raise _Bad(400, "bad since")
            return await self._stream(writer, since)
        if path == "/v1/files" and method == "GET":
            return await self._json(writer, 200, self.files_listing())
        if path.startswith("/v1/file/") and method == "GET":
            return await self._file(writer, path[len("/v1/file/"):])
        if path == "/v1/history" and method == "GET":
            q = parse_qs(url.query)
            try:
                before = q.get("before", [None])[0]
                before = None if before in (None, "") else int(before)
                limit = int(q.get("limit", [HISTORY_DEFAULT])[0])
            except ValueError:
                raise _Bad(400, "bad before or limit")
            return await self._json(writer, 200, self.history(before, limit))
        if path.startswith("/v1/history/") and method == "DELETE":
            try:
                hid = int(path[len("/v1/history/"):])
            except ValueError:
                hid = None
            if hid is not None:
                return await self._json(writer, 200,
                                        self.delete_history(hid))
        if path == "/v1/history" and method == "DELETE":
            day = parse_qs(url.query).get("day", [""])[0]
            if not day:
                raise _Bad(400, "missing day")
            return await self._json(writer, 200,
                                    self.delete_history_day(day))
        if path == "/v1/history/restore" and method == "POST":
            return await self._json(writer, 200, self.restore_history(
                self._parse_json(body).get("messages")))
        if path == "/v1/history/search" and method == "GET":
            q = parse_qs(url.query)
            term = (q.get("q", [""])[0] or "").strip()
            if not term:
                raise _Bad(400, "missing q")
            try:
                before = q.get("before", [None])[0]
                before = None if before in (None, "") else int(before)
                limit = int(q.get("limit", [HISTORY_DEFAULT])[0])
            except ValueError:
                raise _Bad(400, "bad before or limit")
            return await self._json(
                writer, 200, self.search(term, before, limit))
        if path == "/v1/secret":
            from . import secrets as _sec
            if method == "GET":
                return await self._json(writer, 200,
                                        {"secrets": _sec.listing()})
            if method == "POST":
                obj = self._parse_json(body)
                try:
                    _sec.save(str(obj.get("name", "")),
                              obj.get("value"), obj.get("hosts") or [])
                except _sec.SecretError as e:
                    raise _Bad(400, str(e))
                return await self._json(writer, 200, {"ok": True})
            if method == "DELETE":
                nm = parse_qs(url.query).get("name", [""])[0]
                return await self._json(
                    writer, 200, {"ok": _sec.delete(nm)})
            raise _Bad(405, "method not allowed")
        if path == "/v1/goal" and method == "GET":
            return await self._goal(writer, "list", None)
        if path == "/v1/goal" and method == "POST":
            return await self._goal(writer, "add", self._parse_json(body))
        if path == "/v1/goal" and method == "DELETE":
            q = parse_qs(url.query)
            raw = q.get("id", [None])[0]
            if raw is None and body:
                raw = self._parse_json(body).get("id")
            # strict whole-number id: "3.0", true and "x" are all bad
            if isinstance(raw, bool) or not re.fullmatch(
                    r"[0-9]+", str(raw if raw is not None else "")):
                raise _Bad(400, "bad id")
            return await self._goal(writer, "stop", {"id": int(str(raw))})
        if path == "/v1/memory" and method == "GET":
            q = parse_qs(url.query)
            try:
                limit = int(q.get("limit", ["50"])[0])
                before = q.get("before", [None])[0]
                before = None if before in (None, "") else int(before)
            except ValueError:
                raise _Bad(400, "bad before or limit")
            kind = q.get("kind", [None])[0] or None
            term = q.get("q", [None])[0] or None
            return await self._json(writer, 200, {
                "ok": True,
                "memories": self.store.memory_list(
                    kind=kind, query=term, limit=limit, before=before)})
        if path == "/v1/memory/files" and method == "GET":
            from . import memfiles
            d = self.store_dir()
            return await self._json(writer, 200, {
                "ok": True,
                "files": [memfiles.info(d, k) for k in memfiles.FILES],
                "settings": memfiles.settings(self.store)})
        if path == "/v1/memory/files" and method in ("PUT", "POST"):
            from . import memfiles
            obj = self._parse_json(body)
            st = obj.get("settings")
            if not isinstance(st, dict):
                raise _Bad(400, "want settings")
            try:
                cur = memfiles.set_settings(self.store, **st)
            except memfiles.MemFileError as e:
                raise _Bad(400, str(e))
            return await self._json(writer, 200, {"ok": True,
                                                  "settings": cur})
        mf = re.fullmatch(r"/v1/memory/file/([A-Za-z]+)(?:\.md)?", path)
        if mf:
            from . import memfiles
            key = mf.group(1).lower()
            if key not in memfiles.FILES:
                raise _Bad(404, "file is soul, user or memory")
            d = self.store_dir()
            if method == "GET":
                i = memfiles.info(d, key)
                return await self._json(writer, 200, {
                    "ok": True, "text": i["text"], "limit": i["max_chars"],
                    "used": i["chars"], "mtime": i["mtime"],
                    "name": i["name"]})
            if method not in ("POST", "PUT"):
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body)
            text = obj.get("text")
            if not isinstance(text, str):
                raise _Bad(400, "missing text")
            base = obj.get("base_mtime")
            if base is not None and (isinstance(base, bool) or not
                                     isinstance(base, (int, float))):
                raise _Bad(400, "base_mtime is a number")
            lim = memfiles.MAX_CHARS[key]
            used = len(memfiles.clean(text))
            from .tools import looks_secret as _ls
            from .redact import redact as _red
            if _ls(text) or _red(text) != text:
                return await self._json(writer, 400, {
                    "ok": False, "error": "never store secrets in memory "
                    "files; use the key screens", "limit": lim,
                    "used": used})
            if used > lim:
                return await self._json(writer, 413, {
                    "ok": False, "error": f"{memfiles.FILES[key]} holds at "
                    f"most {lim} characters", "limit": lim, "used": used})
            try:
                out = memfiles.write(d, key, text, base)
            except memfiles.MemFileError as e:
                code = 409 if "changed since" in str(e) else 400
                return await self._json(writer, code, {
                    "ok": False, "error": str(e), "limit": lim,
                    "used": used})
            self.store.audit_add("app", "memory_file", key)
            return await self._json(writer, 200, {
                "ok": True, "text": out["text"], "limit": out["max_chars"],
                "used": out["chars"], "mtime": out["mtime"]})
        if path == "/v1/summary/versions" and method == "GET":
            return await self._json(writer, 200, {
                "ok": True,
                "versions": self.store.summary_versions("chat", 50)})
        if path == "/v1/summary/restore" and method == "POST":
            obj = self._parse_json(body)
            vid = _strict_id(obj.get("id"))
            if not self.store.summary_restore(vid):
                raise _Bad(404, "no such summary version")
            self.store.audit_add("app", "summary_restore", f"id={vid}")
            return await self._json(writer, 200, {"ok": True})
        if path == "/v1/summary/rebuild" and method == "POST":
            return await self._control(writer, "rebuild_summary")
        if path == "/v1/commitments" and method == "GET":
            st = parse_qs(url.query).get("status", ["open"])[0]
            try:
                rows = self.store.commitments(st)
            except ValueError:
                raise _Bad(400, "status is open, done, cancelled or all")
            return await self._json(writer, 200, {
                "ok": True, "commitments": rows})
        if path == "/v1/board" and method == "GET":
            # the task rows as a board: doing, needs you, done. Read only,
            # and it invents nothing - a task in no column is not shown
            try:
                limit = int(parse_qs(url.query).get("limit", ["100"])[0])
            except (TypeError, ValueError):
                raise _Bad(400, "limit must be a number")
            board = self.store.board(limit)
            return await self._json(writer, 200, {"ok": True, **board})
        if path == "/v1/commitments/status" and method == "POST":
            obj = self._parse_json(body)
            cid = _strict_id(obj.get("id"))
            st = obj.get("status")
            if not isinstance(st, str) or st not in self.store.COMMIT_STATUS:
                raise _Bad(400, "status is open, done or cancelled")
            out = self.store.commitment_set(cid, st)
            if out is None:
                raise _Bad(404, "no such commitment")
            self.store.audit_add("app", "commitment", f"id={cid} {st}")
            return await self._json(writer, 200, {"ok": True,
                                                  "commitment": out})
        if path.startswith("/v1/import"):
            return await self._import(method, path, url, writer, body)
        if path == "/v1/memory/probe" and method == "GET":
            try:
                last = json.loads(self.store.kv_get("paraphrase_probe", "{}"))
            except ValueError:
                last = {}
            return await self._json(writer, 200, {"ok": True, "last": last})
        if path == "/v1/audit/secrets" and method == "POST":
            obj = self._parse_json(body)
            sc = obj.get("scrub", False)
            if not isinstance(sc, bool):
                raise _Bad(400, "scrub must be a boolean")
            from . import audit
            out = audit.secret_audit(self.store, scrub=sc)
            self.store.audit_add("app", "secret_audit",
                                 f"found={sum(out['found'].values())} "
                                 f"scrubbed={out['scrubbed']}")
            return await self._json(writer, 200, {"ok": True, **out})
        if path == "/v1/constraints" and method == "GET":
            return await self._json(writer, 200, {
                "ok": True, "constraints": self.store.constraints()})
        if path == "/v1/constraints" and method == "POST":
            obj = self._parse_json(body)
            text = obj.get("text")
            if not isinstance(text, str) or not text.strip():
                raise _Bad(400, "missing text")
            try:
                out = self.store.constraint_add(text, "owner")
            except ValueError as e:
                raise _Bad(400, str(e))
            self.store.audit_add("app", "constraint_add", f"id={out['id']}")
            return await self._json(writer, 200, {"ok": True,
                                                  "constraint": out})
        if path == "/v1/constraints/remove" and method == "POST":
            obj = self._parse_json(body)
            cid = _strict_id(obj.get("id"))
            if not self.store.constraint_remove(cid, owner=True):
                raise _Bad(404, "no such constraint")
            self.store.audit_add("app", "constraint_remove", f"id={cid}")
            return await self._json(writer, 200, {"ok": True})
        if path == "/v1/memory/edit" and method == "POST":
            obj = self._parse_json(body)
            mid = _strict_id(obj.get("id"))
            text = obj.get("text")
            kind = obj.get("kind")
            status = obj.get("status")
            for v in (text, kind, status):
                if v is not None and not isinstance(v, str):
                    raise _Bad(400, "text, kind and status must be strings")
            try:
                out = self.store.memory_edit(
                    mid, text=text, kind=kind, status=status)
            except ValueError as e:
                raise _Bad(400, str(e))
            if out is None:
                raise _Bad(404, "no such memory")
            self.store.audit_add("app", "memory_edit", f"id={mid}")
            return await self._json(writer, 200, out)
        if path == "/v1/memory/pin" and method == "POST":
            obj = self._parse_json(body)
            mid = _strict_id(obj.get("id"))
            pinned = obj.get("pinned", True)
            if not isinstance(pinned, bool):
                raise _Bad(400, "pinned must be a boolean")
            out = self.store.memory_pin(mid, pinned)
            if out is None:
                raise _Bad(404, "no such memory")
            return await self._json(writer, 200, out)
        if path == "/v1/memory" and method == "DELETE":
            raw = parse_qs(url.query).get("id", [""])[0]
            if not re.fullmatch(r"[0-9]+", raw):
                raise _Bad(400, "missing id")
            mid = int(raw)
            if not self.store.memory_delete(mid):
                raise _Bad(404, "no such memory")
            self.store.audit_add("app", "memory_delete", f"id={mid}")
            return await self._json(writer, 200, {"ok": True, "id": mid})
        if path == "/v1/memory/notes" and method == "GET":
            q = parse_qs(url.query)
            try:
                days = int(q.get("days", ["30"])[0])
                limit = int(q.get("limit", ["100"])[0])
            except ValueError:
                raise _Bad(400, "bad days or limit")
            term = q.get("q", [None])[0] or None
            return await self._json(writer, 200, {
                "ok": True,
                "notes": self.store.notes_list(
                    days=days, query=term, limit=limit,
                    tz=getattr(self, "tz", None))})
        if path == "/v1/memory/notes/edit" and method == "POST":
            obj = self._parse_json(body)
            nid = _strict_id(obj.get("id"))
            text = obj.get("text")
            if not isinstance(text, str):
                raise _Bad(400, "missing text")
            try:
                out = self.store.notes_edit(nid, text)
            except ValueError as e:
                raise _Bad(400, str(e))
            if out is None:
                raise _Bad(404, "no such note")
            return await self._json(writer, 200, out)
        if path == "/v1/memory/notes" and method == "DELETE":
            raw = parse_qs(url.query).get("id", [""])[0]
            if not re.fullmatch(r"[0-9]+", raw):
                raise _Bad(400, "missing id")
            nid = int(raw)
            if not self.store.notes_delete(nid):
                raise _Bad(404, "no such note")
            return await self._json(writer, 200, {"ok": True, "id": nid})
        if path == "/v1/memory/tombstones" and method == "GET":
            return await self._json(writer, 200, {
                "ok": True, "tombstones": self.store.tombstones_list(),
                "total": len(self.store.tombstones_list()),
                "cap": self.store.TOMBSTONE_CAP})
        if path == "/v1/memory/tombstones" and method == "DELETE":
            tid = parse_qs(url.query).get("id", [""])[0]
            if not re.fullmatch(r"[0-9a-f]{8}", tid):
                raise _Bad(400, "missing id")
            if not self.store.tombstone_delete(tid):
                raise _Bad(404, "no such tombstone")
            self.store.audit_add("app", "tombstone_delete", f"id={tid}")
            return await self._json(writer, 200, {"ok": True, "id": tid})
        if path == "/v1/memory/export" and method == "GET":
            return await self._json(writer, 200, {
                "ok": True, "markdown": self.store.memory_export()})
        if path == "/v1/memory/import" and method == "POST":
            obj = self._parse_json(body)
            txt = obj.get("text")
            b64 = obj.get("data_b64")
            if isinstance(b64, str) and b64:
                import base64
                import binascii
                try:
                    raw = base64.b64decode(b64, validate=False)
                except (binascii.Error, ValueError):
                    raise _Bad(400, "data_b64 is not base64")
                txt = raw.decode("utf-8", errors="replace")
            if not isinstance(txt, str) or not txt.strip():
                raise _Bad(400, "send text or data_b64 (memory export markdown)")
            counts = self.store.memory_import(txt)
            self.store.audit_add("app", "memory_import",
                                 f"staged={counts['staged']}")
            return await self._json(writer, 200, {"ok": True, **counts})
        if path == "/v1/memory/forget" and method == "POST":
            obj = self._parse_json(body)
            topic = obj.get("topic")
            if not isinstance(topic, str) or not topic.strip():
                raise _Bad(400, "missing topic")
            try:
                prev = self.store.forget_preview(topic.strip())
            except ValueError as e:
                raise _Bad(400, str(e))
            return await self._json(writer, 200, prev)
        if path == "/v1/memory/forget/confirm" and method == "POST":
            obj = self._parse_json(body)
            token = obj.get("token")
            if not isinstance(token, str) or not token:
                raise _Bad(400, "missing token")
            purge = obj.get("purge_history", False)
            if not isinstance(purge, bool):
                raise _Bad(400, "purge_history must be a boolean")
            out = self.store.forget_confirm(token, purge_history=purge)
            if out is None:
                raise _Bad(404, "unknown or expired token")
            self.store.audit_add(
                "app", "forget_confirm",
                f"mem={out['removed_memories']} "
                f"notes={out['removed_notes']} "
                f"hist={out['purged_history']}")
            return await self._json(writer, 200, out)
        if path == "/v1/side" or path.startswith("/v1/side/"):
            return await self._side(method, path, url, writer, body)
        if path == "/v1/sessions" and method == "GET":
            inc = parse_qs(url.query).get("snoozed", [""])[0] == "1"
            return await self._json(
                writer, 200, self.store.list_sessions(include_snoozed=inc))
        if path == "/v1/sessions/snooze" and method == "POST":
            obj = self._parse_json(body)
            sid = obj.get("id")
            if not isinstance(sid, str) or not sid:
                raise _Bad(400, "missing id")
            try:
                if obj.get("clear"):
                    at = 0.0
                elif obj.get("until") is not None:
                    at = float(obj["until"])
                else:
                    at = time.time() + 60 * float(obj.get("minutes", 60))
            except (TypeError, ValueError):
                raise _Bad(400, "until or minutes must be a number")
            if not obj.get("clear") and at <= time.time():
                raise _Bad(400, "the wake time is in the past")
            if at - time.time() > 366 * 86400:
                raise _Bad(400, "snooze for a year at most")
            out = self.store.snooze_session(sid, at)
            if out is None:
                raise _Bad(404, "no such session")
            return await self._json(writer, 200, out)
        if path == "/v1/sessions/resume" and method == "POST":
            obj = self._parse_json(body)
            sid = obj.get("id")
            if not isinstance(sid, str) or not sid:
                raise _Bad(400, "missing id")
            if self.store.session_is_live(sid):
                return await self._json(writer, 200, {
                    "ok": True, "id": sid, "already_live": True,
                    "history_changed": False})
            if self.on_session_resume is not None:
                busy = self.on_session_resume(sid)
                if busy:
                    raise _Bad(409, busy)
            out = self.store.resume_session(sid)
            if out is None:
                raise _Bad(404, "no such session")
            self.store.clear_snooze(sid)        # opening it wakes it
            self.store.clear_snooze("chat")
            # off the event loop: the rebuild is all SQLite work
            await asyncio.to_thread(self._reload_chat_log)
            if self.on_session_resumed is not None:
                self.on_session_resumed(sid)
            out["history_changed"] = not out.get("already_live", False)
            return await self._json(writer, 200, out)
        if path == "/v1/sessions/rename" and method == "POST":
            obj = self._parse_json(body)
            sid, title = obj.get("id"), obj.get("title")
            if not isinstance(sid, str) or not sid:
                raise _Bad(400, "missing id")
            if not isinstance(title, str) or not title.strip():
                raise _Bad(400, "missing title")
            try:
                out = self.store.rename_session(sid, title)
            except ValueError as e:
                raise _Bad(400, str(e))
            if out is None:
                raise _Bad(404, "no such session")
            return await self._json(writer, 200, out)
        if path == "/v1/sessions" and method == "DELETE":
            q = parse_qs(url.query)
            sid = q.get("id", [""])[0]
            if not sid:
                raise _Bad(400, "missing id")
            hard = q.get("purge", [""])[0] == "1"
            try:
                out = self.store.delete_session(sid, hard=hard)
            except ValueError as e:
                raise _Bad(400, str(e))
            if out is None:
                raise _Bad(404, "no such session")
            return await self._json(writer, 200, out)
        if path == "/v1/sessions/restore" and method == "POST":
            obj = self._parse_json(body)
            sid = obj.get("id")
            if not isinstance(sid, str) or not sid:
                raise _Bad(400, "missing id")
            out = self.store.restore_session(sid)
            if out is None:
                raise _Bad(404, "nothing to restore")
            return await self._json(writer, 200, out)
        if path == "/v1/tool" and method == "POST":
            return await self._tool(writer, self._parse_json(body))
        if path == "/v1/provider-env":
            return await self._provider_env(writer, method, url, body)
        if path == "/v1/messaging" or path.startswith("/v1/messaging/"):
            return await self._messaging(writer, method, path, body)
        if path.startswith("/v1/telegram/onboarding"):
            return await self._tg_onboarding(writer, method, path, body)
        if path == "/v1/telegram" and method == "GET":
            return await self._control(writer, "telegram")
        if path in ("/v1/telegram/approve", "/v1/telegram/revoke"):
            if method != "POST":
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body)
            arg = str(obj.get("code" if path.endswith("approve")
                              else "user", "")).strip()
            if not arg:
                raise _Bad(400, "missing code" if path.endswith("approve")
                           else "missing user")
            return await self._control(
                writer, ("telegram_approve:" if path.endswith("approve")
                         else "telegram_revoke:") + arg)

        if path == "/v1/commands":
            if method != "GET":
                raise _Bad(405, "method not allowed")
            # the whole catalog, including the entries the app blocks: the
            # mobile_safe flags are enforced when a command is sent from the
            # app (agent._command), not by leaving anything out of the list
            return await self._control(writer, "commands")
        if path == "/v1/models":
            if method == "GET":
                return await self._models(writer, "list", None)
            if method == "POST":
                obj = self._parse_json(body)
                if isinstance(obj, dict) and "context_window" in obj:
                    await self._mc("set", {"context_window": obj["context_window"]})
                    obj = {k: v for k, v in obj.items() if k != "context_window"}
                    if not obj:
                        return await self._models(writer, "list", None)
                if not isinstance(obj, dict) or not (
                        {"default", "reasoning_level", "fast"} & set(obj)):
                    raise _Bad(400, "want default, reasoning_level, "
                                    "context_window and/or fast")
                if "fast" in obj and not isinstance(obj["fast"], bool):
                    raise _Bad(400, "fast must be true or false")
                for k in ("default", "reasoning_level"):
                    if k in obj and obj[k] is not None \
                            and not isinstance(obj[k], str):
                        raise _Bad(400, f"{k} must be a string or null")
                return await self._models(writer, "set", obj)
            raise _Bad(405, "method not allowed")
        if path == "/v1/model-config":
            if self.on_model_config is None:
                raise _Bad(404, "model config not available")
            if method not in ("GET", "POST"):
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body) if method == "POST" else None
            if method == "POST" and not isinstance(obj, dict):
                raise _Bad(400, "want a json object")
            r = self.on_model_config("set" if method == "POST" else "get", obj)
            if asyncio.iscoroutine(r):
                r = await r
            if r.get("error"):
                return await self._json(writer, 400, {"ok": False, **r})
            return await self._json(writer, 200, {"ok": True, **r})
        if path == "/v1/provider/models" and method == "GET":
            if self.on_provider_models is None:
                raise _Bad(404, "model lists not available")
            nm = parse_qs(url.query).get("name", [""])[0]
            if not nm:
                raise _Bad(400, "missing name")
            r = await self.on_provider_models(nm)
            if r.get("error"):
                raise _Bad(int(r.get("status") or 502), r["error"])
            return await self._json(writer, 200, {"ok": True, **r})
        if path == "/v1/provider" and method == "GET":
            return await self._provider(writer, "list", None, with_models=True)
        if path == "/v1/provider" and method == "POST":
            obj = self._parse_json(body)
            name = obj.get("name")
            if name is not None and not isinstance(name, str):
                raise _Bad(400, "name must be a string or null")
            if obj.get("model") is not None:
                if not isinstance(obj["model"], str) or not name:
                    raise _Bad(400, "model needs a provider name")
                await self._mc("set", {"models": {name: obj["model"]}})
            return await self._provider(writer, "set", name, with_models=True)
        if path == "/v1/fallbacks":
            if method == "GET":
                return await self._json(writer, 200, await self._fallbacks())
            if method != "POST":
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body)
            cur = [{"provider": x["provider"], "model_id": x.get("model_id", "")}
                   for x in (await self._fallbacks())["fallbacks"]]
            def norm(x):
                if isinstance(x, str):
                    x = {"provider": x}
                if not isinstance(x, dict) or not isinstance(x.get("provider"), str):
                    raise _Bad(400, "fallbacks is [{provider, model_id?}]")
                m = x.get("model_id") if x.get("model_id") is not None else x.get("model")
                return {"provider": x["provider"], "model_id": m or ""}
            if "fallbacks" in obj:
                lst = obj["fallbacks"]
                if not isinstance(lst, list):
                    raise _Bad(400, "fallbacks is [{provider, model_id?}]")
                cur = []
                for x in lst:
                    it = norm(x)
                    if it not in cur:      # exact repeats collapse
                        cur.append(it)
            if isinstance(obj.get("add"), dict):
                it = norm(obj["add"])
                if it in cur:
                    raise _Bad(409, "already in the list")
                cur.append(it)
            if "remove" in obj:
                r = obj["remove"]
                r = norm(r) if isinstance(r, dict) else {"provider": r, "model_id": None}
                hit = [i for i in cur if i["provider"] == r["provider"]
                       and (r["model_id"] is None or i["model_id"] == r["model_id"])]
                if not hit:
                    raise _Bad(404, "not in the list")
                cur.remove(hit[0])
            await self._mc("set", {"fallback_items": cur})
            return await self._json(writer, 200, await self._fallbacks())
        if path == "/v1/settings/subagents":
            if method in ("POST", "PUT"):
                obj = self._parse_json(body)
                keymap = {"max_workers": "parallel", "worker_max_steps": "max_steps",
                          "timeout": "timeout", "reasoning": "reasoning_effort",
                          "model": "model", "provider": "model",
                          "model_id": "model_id"}
                bad = set(obj) - set(keymap)
                if bad:
                    raise _Bad(400, "unknown key " + sorted(bad)[0])
                if "provider" in obj and "model" in obj \
                        and obj["provider"] != obj["model"]:
                    raise _Bad(400, "provider and model are the same field")
                if obj.get("provider") == "inherit":
                    obj = dict(obj, provider=None)
                if obj.get("model") == "inherit":
                    obj = dict(obj, model=None)
                if obj.get("model_id") and obj.get("provider", obj.get("model", "x")) is None:
                    raise _Bad(400, "model_id needs a provider")
                sets = {keymap[k]: v for k, v in obj.items()}
                if sets.get("model", "x") is None:
                    sets["model_id"] = None       # inherit: no own model
                await self._mc("set", {"subagents": sets})
            sa = (await self._mc("get", None))["subagents"]
            return await self._json(writer, 200, {
                "ok": True, "max_workers": sa["parallel"],
                "worker_max_steps": sa["max_steps"], "timeout": sa["timeout"],
                "reasoning": sa["reasoning_effort"], "model": sa["model"],
                "provider": sa["model"], "model_id": sa["model_id"]})
        if path in ("/v1/device", "/v1/device/status", "/v1/device/status"):
            if method == "GET":
                return await self._json(writer, 200, {
                    "ok": True, **json.loads(
                        self.store.kv_get("device_state", "{}") or "{}")})
            if method not in ("POST", "PUT"):
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body)
            try:
                old = json.loads(self.store.kv_get("device_state", "{}")
                                 or "{}")
            except ValueError:
                old = {}
            stg = obj.get("storage")
            afa = obj.get("all_files_access")
            if afa is None and isinstance(stg, dict):
                # nested form: {"storage": {"all_files": bool}}
                afa = stg.get("all_files_access", stg.get("all_files"))
            if afa is not None and not isinstance(afa, bool):
                raise _Bad(400, "all_files_access is true or false")
            if afa is not None:
                old["all_files_access"] = afa
                if "battery" not in obj:
                    self.store.kv_set("device_state", json.dumps(old))
                    return await self._json(writer, 200, {"ok": True})
            bt = obj.get("battery")
            if isinstance(bt, int) and not isinstance(bt, bool):
                bt = {"level": bt, "charging": obj.get("charging")}   # flat form
            if not isinstance(bt, dict):
                raise _Bad(400, "battery is {level, charging, plugged, status, ts}")
            lv = bt.get("level")
            if not (type(lv) is int and 0 <= lv <= 100):
                raise _Bad(400, "level is a whole number 0 to 100")
            ch = bt.get("charging")
            if ch is not None and not isinstance(ch, bool):
                raise _Bad(400, "charging is true or false")
            plugged = bt.get("plugged")
            if plugged not in (None, "ac", "usb", "wireless", "none"):
                raise _Bad(400, "plugged is ac, usb, wireless or none")
            status = bt.get("status")
            if status not in (None, "charging", "discharging", "full",
                              "not_charging", "unknown"):
                raise _Bad(400, "unknown status")
            now = time.time()
            ts = bt.get("ts")
            if not isinstance(ts, (int, float)) or isinstance(ts, bool) \
                    or ts > now + 300 or ts < now - 86400:
                ts = now              # missing or implausible: server time
            st = {"battery": lv, "charging": ch, "plugged": plugged,
                  "status": status, "ts": float(ts)}
            if isinstance(old.get("all_files_access"), bool):
                st["all_files_access"] = old["all_files_access"]
            self.store.kv_set("device_state", json.dumps(st))
            return await self._json(writer, 200, {"ok": True})
        if path == "/v1/settings/auxiliary":
            if method in ("POST", "PUT"):
                obj = self._parse_json(body)
                items = obj.get("tasks") if isinstance(obj.get("tasks"), dict) \
                    else ({obj["task"]: {"provider": obj.get("provider"),
                                         "model_id": obj.get("model_id")}}
                          if "task" in obj else None)
                if items is None:
                    raise _Bad(400, "send {task, provider, model_id} or {tasks: {...}}")
                await self._mc("set", {"aux": items})
            elif method != "GET":
                raise _Bad(405, "method not allowed")
            r = await self._mc("get", None)
            from .agent import AUX_TASKS
            return await self._json(writer, 200, {"ok": True, "tasks": [
                {"task": t, "label": AUX_TASKS[t],
                 "provider": r["aux"][t]["provider"],
                 "model_id": r["aux"][t]["model_id"]} for t in AUX_TASKS]})
        if path == "/v1/cron":
            if method == "GET":
                return await self._control(writer, "cron")
            if method == "POST":
                obj = self._parse_json(body)
                if not obj.get("when") or not obj.get("text"):
                    raise _Bad(400, "missing when or text")
                return await self._control(
                    writer, "cron_create:" + json.dumps(
                        {"when": str(obj["when"]),
                         "text": str(obj["text"])}))
            raise _Bad(405, "method not allowed")
        if path in ("/v1/cron/pause", "/v1/cron/resume",
                    "/v1/cron/delete", "/v1/cron/mark"):
            if method != "POST":
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body)
            sid = obj.get("id")
            if type(sid) is not int:
                try:
                    sid = int(sid) if isinstance(sid, str) else None
                except ValueError:
                    sid = None
            if sid is None:
                raise _Bad(400, "missing id")
            verb = path.rsplit("/", 1)[-1]
            if verb == "mark":
                full = 1 if obj.get("full_tools") is True else 0
                return await self._control(writer,
                                           f"cron_mark:{sid}:{full}")
            return await self._control(writer, f"cron_{verb}:{sid}")

        if path == "/v1/subagents" or path.startswith("/v1/subagents/"):
            return await self._subagents(method, path, url, writer)
        if path == "/v1/session/new":
            if method != "POST":
                raise _Bad(405, "method not allowed")
            return await self._control(writer, "new")
        if path == "/v1/clear":          # alias of /v1/chat/clear
            if method not in ("POST", "DELETE"):
                raise _Bad(405, "method not allowed")
            return await self._control(writer, "clear")
        if path in ("/v1/stop", "/v1/pause", "/v1/resume", "/v1/chat/clear"):
            if method != "POST":
                raise _Bad(405, "method not allowed")
            action = path.rsplit("/", 1)[-1]
            if action == "pause" and body:
                # {"paused": false} on /v1/pause means resume
                try:
                    want = json.loads(body).get("paused")
                except (ValueError, AttributeError):
                    want = None
                if want is False:
                    action = "resume"
            return await self._control(writer, action)
        if path == "/v1/skills" or path.startswith("/v1/skills/"):
            return await self._skills(method, path, writer, body)
        if path == "/v1/mcp/approve":
            if method != "POST":
                raise _Bad(405, "method not allowed")
            if self.on_mcp_approve is None:
                raise _Bad(404, "mcp is not set up")
            h = self._parse_json(body).get("config_hash")
            if not isinstance(h, str) or not h:
                raise _Bad(400, "config_hash is required (from GET /v1/mcp)")
            st = await self.on_mcp_approve(h)
            if st is None:
                raise _Bad(409, "config_hash does not match the current "
                                "mcp.json; reload /v1/mcp and review again")
            return await self._json(writer, 200, {"ok": True, **st})
        if path == "/v1/mcp":
            if method != "GET":
                raise _Bad(405, "method not allowed")
            st = self.on_mcp() if self.on_mcp else {"servers": [],
                                                    "problems": []}
            return await self._json(writer, 200, {"ok": True, **st})
        if path in ("/v1/health", "/v1/message", "/v1/approval",
                    "/v1/approval/pending", "/v1/models", "/v1/commands",
                    "/v1/session/new",
                    "/v1/events", "/v1/history", "/v1/history/search",
                    "/v1/history/restore", "/v1/goal", "/v1/sessions",
                    "/v1/sessions/resume", "/v1/sessions/rename",
                    "/v1/sessions/snooze",
                    "/v1/sessions/restore",
                    "/v1/clear", "/v1/provider/models", "/v1/model-config", "/v1/fallbacks",
                    "/v1/settings/subagents", "/v1/settings/auxiliary", "/v1/device", "/v1/side", "/v1/side/message", "/v1/side/messages",
                    "/v1/side/rename", "/v1/side/delete", "/v1/side/cleanup",
                    "/v1/memory",
                    "/v1/memory/edit", "/v1/memory/pin",
                    "/v1/commitments", "/v1/commitments/status",
                    "/v1/constraints", "/v1/constraints/remove", "/v1/audit/secrets", "/v1/memory/probe", "/v1/import",
                    "/v1/import/whatsapp", "/v1/import/start",
                    "/v1/import/resume", "/v1/import/pause", "/v1/import/cancel",
                    "/v1/summary/versions", "/v1/summary/restore",
                    "/v1/summary/rebuild",
                    "/v1/memory/notes", "/v1/memory/notes/edit",
                    "/v1/memory/export", "/v1/memory/forget",
                    "/v1/memory/tombstones",
                    "/v1/memory/forget/confirm") \
                or path.startswith("/v1/file/"):
            raise _Bad(405, "method not allowed")
        raise _Bad(404, "not found")

    async def _import(self, method, path, url, writer, body) -> None:
        """WhatsApp history import: stage a per-chat export, pick the
        owner's sender, run in the background (resumable), pause, cancel."""
        from . import waimport as wi
        import base64
        import binascii
        st = self.store
        cfg_order = getattr(self, "import_date_order", "dmy")
        cfg_tz = getattr(self, "import_timezone", "")

        async def kick():
            if self.on_control is not None:
                try:
                    r = self.on_control("import_kick")
                    if asyncio.iscoroutine(r):
                        await r
                except Exception:
                    pass
        if path == "/v1/import/whatsapp" and method == "POST":
            obj = self._parse_json(body)
            txt, b64 = obj.get("text"), obj.get("data_b64")
            if isinstance(b64, str) and b64:
                try:
                    data = base64.b64decode(b64, validate=False)
                except (binascii.Error, ValueError):
                    raise _Bad(400, "data_b64 is not base64")
            elif isinstance(txt, str) and txt.strip():
                data = txt.encode("utf-8")
            else:
                raise _Bad(400, "send text or data_b64 (.txt or .zip)")
            name = obj.get("name", "")
            if not isinstance(name, str):
                raise _Bad(400, "name is a string")
            tz = obj.get("tz", "")
            if not isinstance(tz, str):
                raise _Bad(400, "tz is a string like Asia/Kolkata")
            tz = tz or cfg_tz
            try:
                out = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: wi.stage(st, data, name, cfg_order, tz))
            except ValueError as e:
                raise _Bad(400, str(e))
            st.audit_add("app", "import_stage", f"id={out['id']}")
            return await self._json(writer, 200, {"ok": True, "import": out})
        if path == "/v1/import" and method == "GET":
            qid = parse_qs(url.query).get("id", [None])[0]
            if qid is not None:
                i = wi.get(st, _strict_id(int(qid)) if qid.isdigit() else -1)
                if i is None:
                    raise _Bad(404, "no such import")
                return await self._json(writer, 200, {"ok": True,
                                                      "import": i})
            return await self._json(writer, 200, {
                "ok": True, "imports": wi.listing(st)})
        if method == "POST" and path in (
                "/v1/import/start", "/v1/import/resume",
                "/v1/import/pause", "/v1/import/cancel"):
            obj = self._parse_json(body)
            iid = _strict_id(obj.get("id"))
            if wi.get(st, iid) is None:
                raise _Bad(404, "no such import")
            act = path.rsplit("/", 1)[1]
            try:
                if act in ("start", "resume"):
                    owner = obj.get("owner_name", "")
                    if not isinstance(owner, str):
                        raise _Bad(400, "owner_name is a string")
                    do = obj.get("date_order")
                    if do is not None and do not in ("dmy", "mdy"):
                        raise _Bad(400, "date_order is dmy or mdy")
                    out = wi.start(st, iid, owner,
                                   approve=obj.get("approve") is True,
                                   date_order=do)
                    await kick()
                elif act == "pause":
                    out = wi.pause(st, iid)
                else:
                    out = wi.cancel(st, iid)
            except ValueError as e:
                raise _Bad(409 if "cannot start" in str(e) else 400, str(e))
            st.audit_add("app", f"import_{act}", f"id={iid}")
            return await self._json(writer, 200, {"ok": True, "import": out})
        raise _Bad(404, "not found")

    async def _goal(self, writer, action: str, payload) -> None:
        """Sustained goals: list, add, stop. 404 when the agent has no
        goal hook, or the id is unknown; 400 on bad goal fields."""
        if self.on_goal is None:
            raise _Bad(404, "not found")
        try:
            r = self.on_goal(action, payload)
            r = await r if asyncio.iscoroutine(r) else r
        except ValueError as e:
            raise _Bad(400, str(e))
        if r is None:
            raise _Bad(404, "not found")
        await self._json(writer, 200, r)

    # ---- endpoints ----

    async def _skills(self, method, path, writer, body=b"") -> None:
        from . import curator, skillledger
        # every write here is the owner acting in the app, so the ledger says
        # "user" and not "agent": the process is ours, the decision is his.
        _tok = skillledger.set_actor("user")
        try:
            return await self._skills_locked(method, path, writer, body)
        finally:
            skillledger.reset_actor(_tok)

    async def _skills_locked(self, method, path, writer, body=b"") -> None:
        from . import curator
        parts = [p for p in path.split("/") if p][2:]      # after v1/skills
        dd = self.data_dir
        def _do(fn, *a):
            try:
                return fn(dd, *a)
            except curator.CuratorError as e:
                raise _Bad(e.status, str(e))
        if not parts:
            if method == "POST":
                o = self._parse_json(body)
                res = _do(curator.create, str(o.get("name", "")),
                          str(o.get("description", "")),
                          str(o.get("body", "")), "owner")
                return await self._json(writer, 200, {"ok": True, **res})
            if method != "GET":
                raise _Bad(405, "method not allowed")
            return await self._json(writer, 200, {
                "ok": True, "skills": curator.listing(dd)})
        if parts == ["import"]:
            if method != "POST":
                raise _Bad(405, "method not allowed")
            from . import skillimport
            o = self._parse_json(body)
            try:
                res = await skillimport.import_skill(
                    dd, str(o.get("url", "")), str(o.get("name", "")))
            except curator.CuratorError as e:
                raise _Bad(e.status, str(e))
            return await self._json(writer, 200, {"ok": True, **res})
        if parts == ["history"]:
            if method != "GET":
                raise _Bad(405, "method not allowed")
            from . import skillledger
            rows = skillledger.list_entries(dd, 20)
            return await self._json(writer, 200, {"ok": True, "entries": rows})
        if parts == ["rollback"]:
            if method != "POST":
                raise _Bad(405, "method not allowed")
            entry_id = str(self._parse_json(body).get("entry") or "").strip()
            if not entry_id:
                raise _Bad(400, "entry is required (from GET /v1/skills/history)")
            if self.on_skill_rollback is None:
                raise _Bad(404, "undoing a skill change is not available here")
            r = self.on_skill_rollback(entry_id)
            if asyncio.iscoroutine(r):
                r = await r
            ok, why = r
            if not ok:
                # the ledger's own sentence, verbatim: a refusal the screen
                # cannot read is a refusal the owner cannot act on
                raise _Bad(409, why)
            self.store.audit_add("app", "skill_rollback", f"entry={entry_id}")
            return await self._json(writer, 200, {"ok": True, "message": why})
        name = parts[0]
        if len(parts) == 2 and parts[1] == "edit" and method == "POST":
            o = self._parse_json(body)
            return await self._json(writer, 200, {"ok": True, **_do(
                curator.edit_safe, name, o.get("description"),
                o.get("body"))})
        if len(parts) == 2 and parts[1] == "update" and method == "POST":
            from . import skillimport
            try:
                res = await skillimport.update_skill(dd, name)
            except curator.CuratorError as e:
                raise _Bad(e.status, str(e))
            return await self._json(writer, 200, {"ok": True, **res})
        if len(parts) == 2 and parts[1] in ("enable", "disable") \
                and method == "POST":
            return await self._json(writer, 200, {"ok": True, **_do(
                curator.set_enabled, name, parts[1] == "enable")})
        if len(parts) == 1 and method in ("PUT", "PATCH"):
            o = self._parse_json(body)
            if method == "PATCH":
                res = _do(curator.patch, name, str(o.get("find", "")),
                          str(o.get("replace", "")))
            else:
                res = _do(curator.edit, name, o.get("description"),
                          o.get("body"))
            return await self._json(writer, 200, {"ok": True, **res})
        if len(parts) == 1 and method == "GET":
            sk = curator.get(dd, name)
            if not sk:
                raise _Bad(404, "no such skill")
            return await self._json(writer, 200, {"ok": True, "skill": sk})
        if len(parts) == 1 and method == "DELETE":
            if not curator.delete(dd, name):
                raise _Bad(404, "no such skill")
            return await self._json(writer, 200, {"ok": True})
        if len(parts) == 2 and parts[1] == "approve" and method == "POST":
            try:
                res = curator.approve(dd, name)
            except curator.CuratorError as e:
                raise _Bad(e.status, str(e))
            return await self._json(writer, 200, {"ok": True, **res})
        raise _Bad(405 if len(parts) <= 2 else 404, "method not allowed")

    async def _side(self, method, path, url, writer, body) -> None:
        if self.on_side is None:
            raise _Bad(404, "side chats are not available")
        q = parse_qs(url.query)
        act = None
        obj = {}
        if path == "/v1/side" and method == "GET":
            act = "list"
            obj = {"q": q.get("q", [""])[0], "before": q.get("before", [""])[0]}
            try:
                obj["limit"] = max(1, min(200, int(q.get("limit", ["50"])[0])))
            except ValueError:
                raise _Bad(400, "bad limit")
        elif path == "/v1/side" and method == "POST":
            act, obj = "create", self._parse_json(body)
        elif path == "/v1/side" and method == "DELETE":
            act, obj = "delete", {"id": q.get("id", [""])[0]}
        elif path == "/v1/side/messages" and method == "GET":
            act = "messages"
            obj = {"id": q.get("id", [""])[0],
                   "limit": (q.get("limit") or ["100"])[0]}
            try:
                obj["limit"] = max(1, min(500, int(obj["limit"])))
            except ValueError:
                raise _Bad(400, "bad limit")
        elif path == "/v1/side/delete" and method == "POST":
            act, obj = "bulk_delete", self._parse_json(body)
        elif path == "/v1/side/cleanup" and method == "POST":
            act = "cleanup"
            obj = self._parse_json(body) if body else {}
        elif path == "/v1/side/rename" and method == "POST":
            act, obj = "rename", self._parse_json(body)
        elif path == "/v1/side/message" and method == "POST":
            act, obj = "message", self._parse_json(body)
            t = obj.get("text", "")
            if not isinstance(t, str) or len(t) > MAX_TEXT:
                raise _Bad(400, "text must be a string under 100k chars")
        if act is None:
            raise _Bad(405, "method not allowed")
        r = self.on_side(act, obj)
        if asyncio.iscoroutine(r):
            r = await r
        if not r.get("ok"):
            raise _Bad(int(r.get("status") or 400), r.get("error") or "failed")
        await self._json(writer, 200, r)

    def _dedupe_get(self, cid: str):
        try:
            d = json.loads(self.store.kv_get("app_client_ids", "{}") or "{}")
            row = d.get(cid)
            return row.get("msg_id") if isinstance(row, dict) else None
        except Exception:
            return None

    def _dedupe_put(self, cid: str, msg_id) -> None:
        # persisted: the replays this stops arrive after a reconnect, which
        # is exactly when the process may have restarted
        try:
            d = json.loads(self.store.kv_get("app_client_ids", "{}") or "{}")
            d[cid] = {"msg_id": msg_id, "ts": self._now()}
            while len(d) > 500:
                d.pop(next(iter(d)))
            self.store.kv_set("app_client_ids", json.dumps(d))
        except Exception:
            pass

    @staticmethod
    def _norm_text(t: str) -> str:
        return re.sub(r"\s+", " ", (t or "").strip().lower())

    def _pending_text_dup(self, text: str):
        """Same app text still waiting on its turn (burst window, chain
        hold, or the handle lock): an outbox replay, not a new message.
        A completed turn clears pending, so a genuine repeat after the
        reply is never deduped."""
        norm = self._norm_text(text)[:300]
        if not norm:
            return None
        try:
            d = json.loads(self.store.kv_get("pending_msgs", "{}") or "{}")
            for mid, t in (d.items() if isinstance(d, dict) else []):
                if str(mid).startswith("-") \
                        and self._norm_text(str(t)) == norm:
                    return int(mid)
        except Exception:
            pass
        return None

    async def _message(self, writer, obj: dict) -> None:
        text = obj.get("text", "")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise _Bad(400, "text must be a string under 100k chars")
        atts = obj.get("attachments") or []
        if not isinstance(atts, list):
            raise _Bad(400, "attachments must be a list")
        decoded = []
        for a in atts:
            if not isinstance(a, dict):
                raise _Bad(400, "bad attachment")
            try:
                raw = base64.b64decode(str(a.get("b64", "")), validate=True)
            except Exception:
                raise _Bad(400, "bad base64")
            if len(raw) > MAX_ATTACHMENT:
                raise _Bad(413, "attachment over 50MB")
            decoded.append((safe_name(a.get("name")),
                            str(a.get("mime") or ""), raw))
        if not text.strip() and not decoded:
            raise _Bad(400, "empty message")
        # idempotency BEFORE any state write: a replayed POST (the app
        # retries a message whose events never arrived) must not write a
        # second history row, pending entry or turn. client_id is the
        # durable key; the text fallback covers clients without one.
        cid = obj.get("client_id")
        cid = str(cid)[:80] if cid is not None else None
        if cid:
            prior = self._dedupe_get(cid)
            if prior is not None:
                await self._json(writer, 202, {"ok": True, "msg_id": prior,
                                               "deduped": True})
                return
        # THE INSTALLER'S PROBE IS NOT A MESSAGE FROM HIM (main 12-18). It
        # used to arrive as an ordinary inbound message - same handler, same
        # history row, same model turn - so the model answered a sentence
        # designed to be answered in one line, with no tool call behind it,
        # and his record carried an exchange he never had. A check is answered
        # here, in the app's own feed: nothing reaches the model, nothing is
        # written to his conversation, and the answer is a row /v1/history
        # shows so the installer can still read that the box answers.
        if obj.get("check"):
            self.emit("reply", text=("Install check answered by the app API. "
                                     "The model was not asked and nothing was "
                                     "added to the conversation."))
            hid = self.store.db.execute(
                "SELECT MAX(id) FROM app_history").fetchone()[0]
            if cid:
                self._dedupe_put(cid, hid)
            # THE ANSWER IS NAMED, NOT INFERRED (12-19): the check used to
            # pass on any agent-authored row newer than its post, which is how
            # a worker's sentence passed it on the deployed box. The row this
            # handler just wrote is the only row that can be the answer, so it
            # goes back by id and the check requires that id.
            await self._json(writer, 202, {"ok": True, "msg_id": hid,
                                           "answer_id": hid, "check": True})
            return
        dup_mid = self._pending_text_dup(text.strip())
        if dup_mid is not None:
            ids = self.__dict__.setdefault("_origin_hist", {})
            await self._json(writer, 202, {
                "ok": True, "msg_id": ids.get(dup_mid, dup_mid),
                "deduped": True})
            return
        os.makedirs(self.in_dir, exist_ok=True)
        saved = []
        stamp = int(self._now() * 1000)
        for i, (name, mime, raw) in enumerate(decoded):
            dest = os.path.join(self.in_dir, f"{stamp}-{i}-{name}")
            with open(dest, "wb") as f:
                f.write(raw)
            saved.append({"name": name, "mime": mime, "path": dest})
        hid = None
        if text.strip() or saved:
            hid = self.record_user(text.strip(), saved)
            ids = self.__dict__.setdefault("_origin_hist", {})
            ids[-stamp] = hid
            while len(ids) > 200:
                ids.pop(next(iter(ids)))
        item = {"text": text.strip(), "source": "app",
                "message_id": -stamp, "app_attachments": saved}
        if not item["text"].startswith("/"):
            self._mark_pending(-stamp, item["text"] or "[photo/voice/file]")
        if cid:
            self._dedupe_put(cid, hid)
        try:
            # the app stops treating silence as undelivered once it can
            # see the message was accepted and is waiting for its turn
            self.emit("queued", msg_id=hid, text=text.strip()[:200])
        except Exception as e:      # noqa: BLE001 - a notice never blocks a post
            # A LINE THAT COULD NOT BE SENT IS A FACT (12-18): the app stops
            # treating silence as undelivered only when it sees this event, so
            # a lost one is why a queued message looks stuck. Named.
            self.trace("line_unsaid", where="appapi._message", what="emit",
                       err=type(e).__name__)
        await self._json(writer, 202, {"ok": True, "msg_id": hid})
        # pinned: an unreferenced task can be GC'd before the turn starts
        t = asyncio.ensure_future(self._deliver(item))
        ds = self.__dict__.setdefault("_deliveries", set())
        ds.add(t)
        # A DELIVERY THAT DIES IS SAID (main 12-17): discarding the reference
        # was the whole callback, so a per-item delivery that raised ended
        # with nothing in the log - the same silent-stop shape as a loop
        # whose task ends, one item smaller.
        t.add_done_callback(self._delivery_done)

    def _delivery_done(self, task) -> None:
        """Drop the reference, and say if the delivery broke."""
        try:
            self.__dict__.get("_deliveries", set()).discard(task)
        except Exception:       # noqa: BLE001
            pass
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception:       # noqa: BLE001 - a cancelled task lands here
            return
        if exc is None:
            return
        try:
            self.store._log_line(
                "app_delivery_died",
                err=f"{type(exc).__name__}: {exc}"[:200])
        except Exception:       # noqa: BLE001 - a log never breaks a send
            pass

    def _mark_pending(self, msg_id: int, text: str) -> None:
        """Write the message into the pending list BEFORE telling the app
        202, so a kill between the ack and the turn start is announced at
        the next boot instead of lost (same kv key the agent reads; the
        agent's own add is idempotent). Never blocks the message."""
        try:
            d = json.loads(self.store.kv_get("pending_msgs", "{}") or "{}")
            if not isinstance(d, dict):
                d = {}
            d[str(msg_id)] = (text or "[photo/voice/file]")[:300]
            self.store.kv_set("pending_msgs", json.dumps(d))
        except Exception:
            pass

    async def _tool(self, writer, obj: dict) -> None:
        """Run one browser tool with no model in the loop, for verifying
        the tools on a device: {"name": "browser_open", "args": {...}}."""
        name, args = obj.get("name"), obj.get("args") or {}
        if not isinstance(name, str) or not isinstance(args, dict):
            raise _Bad(400, "want name and args")
        if self.on_tool is None or not name.startswith("browser_"):
            raise _Bad(404, "no such tool")
        r = self.on_tool(name, args)
        if asyncio.iscoroutine(r):
            r = await r
        # a failure is a typed result (browser.Fail), not a guess from the
        # first words; text from other backends falls back to the old check
        from .browser import Fail
        res = str(r)
        bad = isinstance(r, Fail) or res.startswith(
            ("Browser error", "BLOCKED", "FAILED", "error")) or "\nFAILED " in res
        await self._json(writer, 200, {"ok": not bad, "result": res[:20000]})

    async def _models(self, writer, action: str, obj) -> None:
        """The model picker: every model with state, context, price hint
        and reasoning levels, plus this chat's default model and level."""
        if self.on_models is None:
            raise _Bad(404, "model list not available")
        r = self.on_models(action, obj)
        if asyncio.iscoroutine(r):
            r = await r
        if r is None:
            raise _Bad(404, "unknown model")
        if r.get("error"):
            return await self._json(writer, 400, {"ok": False, **r})
        await self._json(writer, 200, {"ok": True, **r})

    async def _mc(self, action, obj):
        if self.on_model_config is None:
            raise _Bad(404, "model config not available")
        r = self.on_model_config(action, obj)
        if asyncio.iscoroutine(r):
            r = await r
        if r.get("error"):
            raise _Bad(400, r["error"])
        return r

    async def _fallbacks(self) -> dict:
        r = await self._mc("get", None)
        by = {m["name"]: m for m in r["models"]}
        return {"ok": True, "fallbacks": [
            {"provider": i["provider"], "model_id": i["model_id"],
             "model": i["model_id"] or by[i["provider"]]["model"],
             "label": by[i["provider"]]["label"]}
            for i in r["fallback_items"] if i["provider"] in by],
            "available": [{"provider": m["name"], "model_id": "",
                           "model": m["model"], "label": m["label"]}
                          for m in r["models"]]}

    async def _provider(self, writer, action: str, name,
                        with_models: bool = False) -> None:
        """list: every provider with its state and the pinned one.
        set: pin the chain to one provider, or back to failover (null)."""
        if self.on_provider is None:
            raise _Bad(404, "provider control not available")
        r = self.on_provider(action, name)
        if asyncio.iscoroutine(r):
            r = await r
        if r is None:
            raise _Bad(404, "unknown provider")
        if r.get("error"):
            raise _Bad(400, r["error"])
        if with_models and self.on_model_config is not None \
                and isinstance(r.get("providers"), list):
            ms = (await self._mc("get", None))["models"]
            host = {m["name"]: m["provider"] for m in ms}
            for p in r["providers"]:
                p["models"] = sorted({m["model"] for m in ms if m["model"]
                                      and m["provider"] == host.get(p["name"])})
        await self._json(writer, 200, {"ok": True, **r})

    async def _subagents(self, method, path, url, writer) -> None:
        """Sub-agent (worker task) view for the app: list with live
        status, one task's final report, cancel, retry from last step."""
        if path == "/v1/subagents":
            if method != "GET":
                raise _Bad(405, "method not allowed")
            q = parse_qs(url.query)
            status = q.get("status", ["all"])[0]
            if status not in ("all", "running", "finished"):
                raise _Bad(400, "status is all, running or finished")
            try:
                limit = int(q.get("limit", ["50"])[0])
            except ValueError:
                raise _Bad(400, "bad limit")
            return await self._control(
                writer, "subagents:" + json.dumps(
                    {"status": status, "limit": limit}))
        parts = path[len("/v1/subagents/"):].split("/")
        try:
            tid = int(parts[0])
        except ValueError:
            raise _Bad(400, "bad id")
        if len(parts) == 1:
            if method != "GET":
                raise _Bad(405, "method not allowed")
            return await self._control(writer, f"subagent:{tid}",
                                       missing_404=True)
        if len(parts) == 2 and parts[1] in ("cancel", "retry"):
            if method != "POST":
                raise _Bad(405, "method not allowed")
            return await self._control(
                writer, f"subagent_{parts[1]}:{tid}", missing_404=True)
        raise _Bad(404, "not found")

    async def _control(self, writer, action: str,
                       missing_404: bool = False) -> None:
        """stop: cancel running work. pause/resume: the emergency stop for
        new automatic work. clear: wipe the chat history."""
        if self.on_control is None:
            raise _Bad(404, "controls not available")
        r = self.on_control(action)
        if asyncio.iscoroutine(r):
            r = await r
        if action == "clear":
            self.clear_history()
        if missing_404 and isinstance(r, dict) and r.get("ok") is False:
            # "no such task" is a 404, "not running"/"not retryable" a 409
            code = 404 if "no such" in str(r.get("error", "")) else 409
            return await self._json(writer, code, r)
        await self._json(writer, 200, {"ok": True, **(r or {})})

    async def _provider_env(self, writer, method, url, body) -> None:
        from . import providerenv as pe
        if getattr(self, "_penv", None) is None:
            self._penv = pe.ProviderEnv(self.data_dir,
                                        getattr(self, "provider_envs", ()))
            self._penv.load_into_env()
        try:
            if method == "GET":
                return await self._json(writer, 200, {
                    "ok": True, "keys": self._penv.listing()})
            if method == "POST":
                obj = self._parse_json(body)
                r = self._penv.set(obj.get("env"), obj.get("value"))
            elif method == "DELETE":
                r = self._penv.delete(
                    parse_qs(url.query).get("env", [""])[0])
            else:
                raise _Bad(405, "method not allowed")
        except pe.ProviderEnvError as e:
            raise _Bad(e.status, e.msg)
        await self._json(writer, 200, {"ok": True, **r})

    async def _messaging(self, writer, method, path, body) -> None:
        from . import messaging as ms
        if getattr(self, "_messaging_store", None) is None:
            self._messaging_store = ms.Messaging(self.data_dir)
        m = self._messaging_store
        live = False
        if self.on_control is not None:
            try:
                r = self.on_control("telegram")
                if asyncio.iscoroutine(r):
                    r = await r
                live = bool((r or {}).get("enabled"))
            except Exception:
                live = False
        rest = path[len("/v1/messaging"):].strip("/")
        try:
            if rest == "":
                if method != "GET":
                    raise _Bad(405, "method not allowed")
                return await self._json(writer, 200, {
                    "ok": True, "platforms": m.listing(live)})
            if "/" in rest:
                raise _Bad(404, "not found")
            if method == "GET":
                one = [p for p in m.listing(live) if p["id"] == rest]
                if not one:
                    raise _Bad(404, "unknown platform")
                return await self._json(writer, 200, {"ok": True, **one[0]})
            if method != "POST":
                raise _Bad(405, "method not allowed")
            obj = self._parse_json(body)
            view = m.update(rest, obj.get("enabled"), obj.get("fields"),
                            obj.get("clear"), live)
        except ms.MessagingError as e:
            raise _Bad(e.status, e.msg)
        await self._json(writer, 200, {"ok": True, **view})

    async def _tg_onboarding(self, writer, method, path, body) -> None:
        from . import onboarding as ob
        if getattr(self, "_onboarding", None) is None:
            self._onboarding = ob.Onboarding(self.data_dir)
        o = self._onboarding
        rest = path[len("/v1/telegram/onboarding"):].strip("/").split("/")
        try:
            if rest == [""] or rest == []:
                raise _Bad(404, "not found")
            if rest == ["start"]:
                if method != "POST":
                    raise _Bad(405, "method not allowed")
                return await self._json(writer, 200, o.start())
            pid = rest[0]
            sub = rest[1] if len(rest) > 1 else ""
            if len(rest) > 2 or sub not in ("", "apply", "token"):
                raise _Bad(404, "not found")
            if sub == "" and method == "GET":
                r = o.status(pid)
            elif sub == "" and method == "DELETE":
                r = o.cancel(pid)
            elif sub == "apply" and method == "POST":
                r = o.apply(pid, self._parse_json(body).get("allowed_user_ids"))
                if self.on_control is not None:
                    c = self.on_control("telegram_restart")
                    if asyncio.iscoroutine(c):
                        await c
            elif sub == "token" and method == "POST":
                r = o.submit_token(pid, self._parse_json(body).get("bot_token"))
            else:
                raise _Bad(405, "method not allowed")
        except ob.OnboardingError as e:
            raise _Bad(e.status, e.msg)
        await self._json(writer, 200, r)

    async def _deliver(self, item: dict) -> None:
        try:
            r = self.on_message(item)
            if asyncio.iscoroutine(r):
                await r
        except Exception as e:
            # was bare-pass: a failed handle() left the app with 202 and
            # silence, and the client retried into a duplicate turn
            import traceback
            print(f"[appapi] deliver failed: {type(e).__name__}: {e}\n"
                  + traceback.format_exc()[-800:], flush=True)

    async def _a2a(self, method, url, headers, body, writer) -> None:
        """POST /a2a submits one envelope; GET /a2a/task/<id> is that peer's
        own task state. The gateway answers both, identity first."""
        if url.path == self.a2a.path and method == "POST":
            status, payload = await self.a2a.submit(headers, body)
            return await self._json(writer, status, payload)
        pre = self.a2a.path + "/task/"
        if url.path.startswith(pre) and method == "GET":
            status, payload = self.a2a.status(
                headers, unquote(url.path[len(pre):]))
            return await self._json(writer, status, payload)
        raise _Bad(404, "not found")

    async def _approval(self, writer, obj: dict) -> None:
        aid, dec = obj.get("id"), obj.get("decision")
        choice, reason = obj.get("choice"), obj.get("reason")
        if dec in ("once", "session", "always", "deny"):
            # the UI's own words: decision=once|session|always|deny
            if choice is None:
                choice = dec
            dec = "no" if dec == "deny" else "yes"
        if not isinstance(aid, str) or not aid or dec not in ("yes", "no"):
            raise _Bad(400, "want id and decision yes|no|once|session|always|deny")
        if choice is not None and choice not in (
                "once", "session", "always", "deny"):
            raise _Bad(400, "choice is once|session|always|deny")
        if reason is not None and (not isinstance(reason, str)
                                   or len(reason) > 500):
            raise _Bad(400, "reason is text up to 500 characters")
        if self.a2a is not None and self.a2a.owns(aid):
            # a card a peer's request put in front of him: decided here, so
            # agent.py never holds a peer's task
            r = await self.a2a.decide(aid, dec == "yes")
            if r == "answered":
                raise _Bad(409, "already answered")
            return await self._json(writer, 200, {"ok": True})
        if self.on_approval is None:
            raise _Bad(404, "unknown approval")
        extra = {k: v for k, v in (("choice", choice), ("reason", reason))
                 if v is not None}
        r = self.on_approval(aid, dec == "yes", **extra)
        if asyncio.iscoroutine(r):
            r = await r
        if r == "answered":
            raise _Bad(409, "already answered")
        if not r:
            raise _Bad(404, "unknown approval")
        await self._json(writer, 200, {"ok": True,
                                       **(r if isinstance(r, dict) else {})})

    async def _approval_pending(self, writer) -> None:
        """Open approval cards as their original events: an app that
        restarted or reconnected rebuilds its cards from this."""
        r = self.on_approval_pending() if self.on_approval_pending else []
        if asyncio.iscoroutine(r):
            r = await r
        r = list(r or [])
        if self.a2a is not None:
            r += self.a2a.pending_cards()
        await self._json(writer, 200, {"ok": True, "approvals": r})

    async def _stream(self, writer, since: int) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Cache-Control: no-store\r\nConnection: close\r\n\r\n")
        await writer.drain()
        cursor = since
        while not self._stopping:
            wake = self._wake
            rows = self.events_since(cursor)
            for ev in rows:
                cursor = ev["seq"]
                writer.write(
                    f"id: {ev['seq']}\ndata: "
                    f"{json.dumps(ev, ensure_ascii=False)}\n\n".encode())
            if rows:
                await writer.drain()
                continue
            try:
                await asyncio.wait_for(wake.wait(), KEEPALIVE)
            except asyncio.TimeoutError:
                writer.write(b": keepalive\n\n")
                await writer.drain()

    def files_listing(self) -> dict:
        """What is actually on this box, in the one place the app shows it.

        The app had a way to fetch a file by name and no way to find one: a
        file in the inbox, a file in out/, and a file split into parts were
        all real and none of them were listed anywhere. This is the listing
        the page draws: name, size, when, where it came from, and whether it
        is one part of a bigger file.

        A split set is presented as a set - one entry with its parts under it
        and the join line - because a part on its own is not a file he can
        use. Everything here is inside the data folder; nothing outside it is
        ever listed or served (the same rule the delivery path keeps).
        """
        root = os.path.realpath(str(self.data_dir))
        # AN INVENTORY HAS TO SAY WHEN IT COULD NOT LOOK (main 12-16). Three
        # directory scans below used to swallow their errors and _entry dropped
        # a file whose stat failed, so "count": N read as "these are all your
        # files" when a folder was unreadable. The page is an inventory of his
        # own data, so it carries which places could not be read and whether
        # the list is complete.
        unreadable: list = []

        def _inside(p: str) -> bool:
            real = os.path.realpath(p)
            return real == root or real.startswith(root + os.sep)

        def _entry(path: str, kind: str) -> dict | None:
            try:
                st = os.stat(path)
            except OSError as e:
                unreadable.append({"where": kind,
                                   "path": os.path.basename(path),
                                   "error": f"{type(e).__name__}: {e}"[:120]})
                return None
            if not _inside(path):
                return None
            return {"name": os.path.basename(path),
                    "size": int(st.st_size),
                    "when": int(st.st_mtime),
                    "kind": kind,
                    "url": "/v1/file/" + quote(os.path.basename(path))}

        files, split = [], {}
        try:
            for name in sorted(os.listdir(self.out_dir)):
                p = os.path.join(self.out_dir, name)
                if not os.path.isfile(p) or name.startswith("."):
                    continue
                e = _entry(p, "delivered")
                if e:
                    files.append(e)
        except FileNotFoundError:
            pass          # not there is not the same as unreadable
        except OSError as e:
            unreadable.append({"where": "delivered", "path": "out",
                               "error": f"{type(e).__name__}: {e}"[:120]})
        inbox = os.path.join(root, "inbox")
        try:
            for name in sorted(os.listdir(inbox)):
                p = os.path.join(inbox, name)
                if not os.path.isfile(p) or name.startswith("."):
                    continue
                e = _entry(p, "inbox")
                if e:
                    files.append(e)
        except FileNotFoundError:
            pass          # not there is not the same as unreadable
        except OSError as e:
            unreadable.append({"where": "inbox", "path": "inbox",
                               "error": f"{type(e).__name__}: {e}"[:120]})
        # HIS DOWNLOADS LIVE IN HIS FOLDER, NOT UNDER data_dir (main 12-16): a
        # download that arrives on its own is copied there by
        # solus/downloads.py, and a page that cannot show it is the same defect
        # one step later.
        from . import downloads as _dl
        from . import shellrun as _sr
        downloads_dir = os.path.realpath(_dl.dest_dir(_sr.workspace_root()))
        _ws_root = os.path.realpath(_sr.workspace_root())

        def _in_his_folder(p: str) -> bool:
            real = os.path.realpath(p)
            return real == _ws_root or real.startswith(_ws_root + os.sep)

        try:
            for name in sorted(os.listdir(downloads_dir)):
                p = os.path.join(downloads_dir, name)
                if not os.path.isfile(p) or name.startswith("."):
                    continue
                # a download lives in HIS folder, not under data_dir, so the
                # containment check above is the wrong one for it
                if not _in_his_folder(p):
                    continue
                try:
                    st = os.stat(p)
                except OSError as e:
                    unreadable.append({"where": "download", "path": name,
                                       "error": f"{type(e).__name__}: "
                                                f"{e}"[:120]})
                    continue
                # no url yet: /v1/file serves what a task delivered, and a
                # download is not one. Listing it is this row; serving it from
                # the app is the next one.
                files.append({"name": name, "size": int(st.st_size),
                              "when": int(st.st_mtime), "kind": "download",
                              "url": ""})
        except FileNotFoundError:
            pass          # not there is not the same as unreadable
        except OSError as e:
            unreadable.append({"where": "download", "path": "Downloads",
                               "error": f"{type(e).__name__}: {e}"[:120]})
        # A FILE A TASK DELIVERED IS IN FILES (12-17). Workers write under
        # out/w<n>/ and the listing only read the top of out/, so the chat
        # could say "It is in the app under Files" about a file the page did
        # not show - while /v1/file served it fine. Same source as the link,
        # so what the page shows and what the link opens cannot disagree.
        # By name, not by path: the link resolves a basename, so two rows
        # with the same name would open the same file and one of them would
        # be a lie about a second copy.
        seen = {f["name"] for f in files}
        for real in self._delivered_paths():
            if os.path.basename(real) in seen:
                continue
            e = _entry(real, "delivered")
            if e:
                files.append(e)
                seen.add(e["name"])
        parts_dir = os.path.join(self.out_dir, "split")
        try:
            for name in sorted(os.listdir(parts_dir)):
                p = os.path.join(parts_dir, name)
                if not os.path.isfile(p) or ".part" not in name:
                    continue
                e = _entry(p, "part")
                if not e:
                    continue
                set_name = name.split(".part", 1)[0]
                split.setdefault(set_name, []).append(e)
        except FileNotFoundError:
            pass          # not there is not the same as unreadable
        except OSError as e:
            unreadable.append({"where": "part", "path": "split",
                               "error": f"{type(e).__name__}: {e}"[:120]})
        sets = []
        for set_name, parts in sorted(split.items()):
            parts.sort(key=lambda x: x["name"])
            sets.append({
                "name": set_name,
                "kind": "split",
                "parts": parts,
                "size": sum(p["size"] for p in parts),
                "when": max(p["when"] for p in parts),
                "join": f"cat {set_name}.part* > {set_name}",
                "url": parts[0]["url"] if parts else ""})
        files.sort(key=lambda x: x["when"], reverse=True)
        return {"count": len(files) + len(sets), "files": files,
                "split_sets": sets,
                # "complete" is the claim the page needs: count is only of the
                # ones I could see, and unreadable says where I could not look
                "complete": not unreadable, "unreadable": unreadable}

    def _delivered_paths(self) -> list[str]:
        """Every file a task registered as delivered, newest task first.

        One source for the link and the listing: /v1/file resolved these
        through the task's delivered-files list while the listing did not,
        so the page and the link disagreed about what exists. Only paths on
        a task's own delivered-files list appear; the data dir itself is
        never served or listed."""
        out: list[str] = []
        try:
            rows = self.store.db.execute(
                "SELECT files FROM tasks WHERE files IS NOT NULL AND "
                "files != '[]' ORDER BY id DESC LIMIT 300").fetchall()
        except Exception:
            return out
        for r in rows:
            try:
                paths = json.loads(r["files"] or "[]")
            except (ValueError, TypeError):
                continue
            for p in paths if isinstance(paths, list) else []:
                real = os.path.realpath(str(p))
                if os.path.isfile(real):
                    out.append(real)
        return out

    def _delivered_file(self, name: str) -> str | None:
        """A delivered file the URL names by basename: workers write to
        the data dir root as often as to out/ (dogfood captest2 G3: the
        /v1/file link 404'd on a file that existed on disk). Only paths
        registered on a task's delivered-files list resolve this way;
        the data dir itself is never served."""
        for real in self._delivered_paths():
            if os.path.basename(real) == name:
                return real
        return None

    async def _download_link(self, method, url, writer) -> None:
        """Serve the one file a live link names. GET and HEAD only."""
        if method not in ("GET", "HEAD"):
            raise _Bad(405, "method not allowed")
        token = url.path[len(filelinks.PREFIX):].strip("/")
        got = filelinks.resolve(self.store, token)
        if not got:
            # expired, unknown and gone all answer the same: a probe cannot
            # tell a link that existed from one that never did
            raise _Bad(404, "not found")
        try:
            with open(got["path"], "rb") as f:
                data = f.read()
        except OSError:
            raise _Bad(404, "not found")
        name = safe_name(got["name"]) or "file"
        ctype = (mimetypes.guess_type(name)[0]
                 or "application/octet-stream")
        await self._send(writer, 200, ctype,
                         b"" if method == "HEAD" else data,
                         f'Content-Disposition: attachment; '
                         f'filename="{name}"\r\n'
                         "Referrer-Policy: no-referrer\r\n")

    async def _file(self, writer, name: str) -> None:
        name = unquote(name)
        if name != safe_name(name) or name.startswith("."):
            raise _Bad(404, "not found")
        base = os.path.realpath(self.out_dir)
        real = os.path.realpath(os.path.join(base, name))
        if not real.startswith(base + os.sep) or not os.path.isfile(real):
            real = self._delivered_file(name)
            if not real:
                raise _Bad(404, "not found")
        with open(real, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        await self._send(writer, 200, ctype, data,
                         f'Content-Disposition: attachment; '
                         f'filename="{name}"\r\n')


def register(app) -> AppAPI:
    """One-line hook for agent.py: builds the API on the agent's store and
    keeps it as app.appapi. The agent then runs `app.appapi.serve()` in its
    loop list and calls `app.appapi.emit(...)` next to each Telegram send."""
    cfg = app.cfg
    api = AppAPI(
        app.store, cfg.data_dir,
        on_message=app.handle,
        on_approval=getattr(app, "app_approval", None),
        on_approval_pending=getattr(app, "app_approval_pending", None),
        on_models=getattr(app, "app_models", None),
        on_control=getattr(app, "app_control", None),
        on_tool=getattr(app, "app_tool", None),
        on_provider=getattr(app, "app_provider", None),
        on_goal=getattr(app, "app_goal", None),
        on_mcp=getattr(app, "app_mcp", None),
        on_mcp_approve=getattr(app, "app_mcp_approve", None),
        on_diag=getattr(app, "app_diag", None),
        on_secret=getattr(app, "app_secret_saved", None),
        on_skill_rollback=getattr(app, "app_skill_rollback", None),
        on_side=getattr(app, "side_action", None),
        on_model_config=getattr(app, "_app_model_config", None),
        on_provider_models=getattr(app, "app_provider_models", None),
        on_session_resume=getattr(app, "app_session_resume", None),
        on_session_resumed=getattr(app, "app_session_resumed", None),
        on_budget_change=getattr(app, "app_budget_changed", None),
        port=int(getattr(cfg, "app_port", PORT)),
        dashboard=bool(getattr(cfg, "app_dashboard", False)))
    api.tz = getattr(cfg, "timezone", None)
    api.import_date_order = getattr(cfg, "import_date_order", "dmy")
    api.import_timezone = getattr(cfg, "import_timezone", "")
    api.provider_envs = {p.api_key_env for p in getattr(cfg, "providers", [])
                         if getattr(p, "api_key_env", "")}
    # OFF BY DEFAULT (row 79): with a2a.enabled unset the module is not even
    # imported, and api.a2a stays None, so nothing answers a peer
    if getattr(cfg, "a2a_enabled", False):
        from . import a2a as _a2a
        api.a2a = _a2a.build(cfg, app.store, emit=api.emit, app=app)
    app.appapi = api
    return api


def mcp_server(app):
    """MCP server mode (row 64), wired to the agent's own hooks, or None.

    OFF IS NOTHING: with cfg.mcp_server false (the default) this returns None
    before solus.mcp_server is even imported, so no server object exists and
    no port is bound. On, the server gets two of the agent's paths and no
    other: tools.run_tool for the call, judged on the chat turn's context it
    is handed, and the agent's request card (_ask_request, which is
    _ask_approval) for approving a client. A worker child never serves."""
    cfg = app.cfg
    if not getattr(cfg, "mcp_server", False) \
            or getattr(app, "_worker_child", False):
        return None
    from . import mcp_server as _mcp_srv
    from . import tools as _tools

    async def run(name, args, ctx):
        return await _tools.run_tool(name, args, ctx, app=app, origin="model")

    async def ask(summary):
        return await app._ask_request(summary)

    return _mcp_srv.McpServer(cfg, app.store, run, ask)
