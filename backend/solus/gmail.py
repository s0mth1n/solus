"""Gmail: search, read, draft and send his mail from the chat.

Four tools, in the shape the front and a worker both read:
mail_search (list matches), mail_read (one message, body as untrusted text),
mail_draft (writes a draft in his Gmail), mail_send (sends it: always shown to
him on an approval card first, in agent.py).

Ported from taylorwilsdon/google_workspace_mcp (MIT, Copyright (c) Taylor
Wilsdon), gmail/gmail_helpers.py and gmail/gmail_tools.py: the MIME build
(EmailMessage with SMTP policy, plain part plus an HTML alternative, In-Reply-To
and References for threading), the body decode (charset fallback chain, Gmail's
unpadded base64url), the block-preserving HTML-to-text extractor, the reply
header derivation, and the subject prefixing. The google-api-python-client
service objects are replaced by httpx calls against the same REST endpoints;
formatting is our own compact one-line-per-message shape.
"""
from __future__ import annotations

import asyncio
import base64
import html as html_mod
import re
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, parsedate_to_datetime
from html.parser import HTMLParser

from . import gauth

API = gauth.GMAIL_API + "/users/me"

# what a single read hands the model. A long thread body costs context and
# teaches nothing after the first few thousand characters; the tail is cut
# with a count so the model knows it is reading part of a message.
BODY_CAP = 6000
LIST_CAP = 25
_SEM = 5


class MailError(ValueError):
    """A refusal that is safe to show the model."""


def _zone(ctx):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(str(getattr(getattr(ctx, "cfg", None), "timezone",
                                    "") or "UTC"))
    except Exception:
        return timezone.utc


def _when(msg: dict, ctx) -> str:
    """The message's date in his zone, from internalDate (Gmail's ordering)."""
    ms = msg.get("internalDate")
    dt = None
    if ms not in (None, ""):
        try:
            dt = datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)
        except (TypeError, ValueError):
            dt = None
    if dt is None:
        hdr = _header(msg, "Date")
        if hdr:
            try:
                dt = parsedate_to_datetime(hdr)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                dt = None
    if dt is None:
        return "date unknown"
    return dt.astimezone(_zone(ctx)).strftime("%a %d %b %H:%M")


def _header(msg: dict, name: str) -> str:
    """One header off a Gmail payload, decoded (RFC 2047 words included)."""
    want = name.lower()
    for h in ((msg.get("payload") or {}).get("headers") or []):
        if str(h.get("name", "")).lower() == want:
            raw = str(h.get("value", "") or "")
            try:
                return str(make_header(decode_header(raw)))
            except Exception:
                return raw
    return ""


# ---------- body decoding (ported: gmail_helpers.decode_part_body) ----------

def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _part_text(part: dict) -> str:
    """Decode one part's body. Gmail serves inline parts as UTF-8 and
    attachment-backed ones in their declared charset; a declared charset of
    ascii/latin-1 is usually a mislabelled UTF-8, so UTF-8 is tried first."""
    body = (part.get("body") or {})
    data = body.get("data")
    if not data:
        return ""
    raw = _b64url(str(data))
    charset = ""
    for h in (part.get("headers") or []):
        if str(h.get("name", "")).lower() == "content-type":
            m = re.search(r"charset=\"?([\w.-]+)", str(h.get("value", "")), re.I)
            if m:
                charset = m.group(1).lower()
    attempts = [(charset or "utf-8", "strict"), ("utf-8", "strict"),
                (charset or "utf-8", "ignore")]
    if charset in ("ascii", "cp1252", "iso-8859-1", "latin-1"):
        attempts = [("utf-8", "strict"), ("cp1252", "strict"),
                    ("cp1252", "ignore")]
    for codec, errors in attempts:
        try:
            return raw.decode(codec, errors)
        except (LookupError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="ignore")


class _BlockText(HTMLParser):
    """HTML to text, keeping block boundaries as line breaks.

    Ported from gmail_helpers._HTMLBlockTextExtractor: a signature or a
    paragraph layout is laid out line by line, so a flattening extractor
    glues "-Erik" onto the next line. Only structural tags emit a newline;
    source whitespace collapses to one space inside a line.
    """

    # AUDITED 12-18 against the upstream set (_HTML_BLOCK_TAGS in
    # gmail_helpers.py): `center` was the one element this port had lost, so a
    # <center> line glued onto whatever followed it. The document-level tags
    # upstream also lists (html, head, title, meta, link, body) stay out on
    # purpose: a message body is a fragment and never carries them.
    _BLOCK = frozenset("""address article aside blockquote center dd div dl dt
        fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li
        main nav ol p pre section table tbody tfoot thead tr ul""".split())

    def __init__(self):
        super().__init__()
        self._out: list = []
        self._skip = False

    def _break(self, force: bool = False) -> None:
        if not self._out:
            return
        if force or self._out[-1] != "\n":
            self._out.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip = True
            return
        if self._skip:
            return
        if tag == "br":
            self._break(force=True)
        elif tag in self._BLOCK:
            self._break()
        elif tag in ("td", "th"):
            if self._out and not self._out[-1].endswith((" ", "\n")):
                self._out.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = False
        elif tag in self._BLOCK and not self._skip:
            self._break()

    def handle_data(self, data):
        if self._skip:
            return
        norm = re.sub(r"\s+", " ", data)
        if norm == " " and (not self._out or self._out[-1] == "\n"):
            return
        self._out.append(norm)

    def text(self) -> str:
        raw = "".join(self._out)
        lines = [" ".join(ln.split()) for ln in raw.splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(markup: str) -> str:
    try:
        p = _BlockText()
        p.feed(markup)
        p.close()
        return p.text()
    except Exception:
        return markup


def _walk(payload: dict, out: dict) -> None:
    """Collect the best text and the HTML fallback from a payload tree."""
    mime = str(payload.get("mimeType") or "")
    parts = payload.get("parts") or []
    if mime == "text/plain" and not out.get("plain"):
        out["plain"] = _part_text(payload)
    elif mime == "text/html" and not out.get("html"):
        out["html"] = _part_text(payload)
    elif mime and not parts and not payload.get("filename") \
            and not out.get("plain") and not out.get("html") \
            and payload.get("body", {}).get("data"):
        out.setdefault("other", _part_text(payload))
    for p in parts:
        if isinstance(p, dict):
            _walk(p, out)


def _attachments(payload: dict, acc: list) -> None:
    for p in (payload.get("parts") or []):
        if not isinstance(p, dict):
            continue
        fn = str(p.get("filename") or "")
        if fn:
            size = int(((p.get("body") or {}).get("size")) or 0)
            acc.append(f"{fn} ({size} bytes)" if size else fn)
        _attachments(p, acc)


def _body_of(msg: dict) -> tuple:
    """(text, html_used) for a full-format message."""
    payload = msg.get("payload") or {}
    got: dict = {}
    _walk(payload, got)
    if got.get("plain"):
        return got["plain"], False
    if got.get("html"):
        return html_to_text(got["html"]), True
    if got.get("other"):
        return got["other"], False
    return "", False


# ---------- search ----------

async def _one_meta(mid: str, sem: asyncio.Semaphore) -> dict:
    async with sem:
        try:
            return await gauth.call(
                "GET", f"{API}/messages/{mid}",
                params={"format": "metadata",
                        "metadataHeaders": ["From", "To", "Subject", "Date"]})
        except gauth.GoogleError:
            return {"id": mid}


async def mail_search(args, ctx, app=None) -> str:
    gauth.require()
    q = str(args.get("query") or "").strip()
    if not q:
        raise MailError("mail_search needs a query: Gmail's own search words "
                        "(from:ana, subject:invoice, is:unread, "
                        "newer_than:7d), or a plain phrase.")
    try:
        limit = int(args.get("limit") or 10)
    except (TypeError, ValueError):
        limit = 10
    limit = max(1, min(limit, LIST_CAP))
    params = {"q": q, "maxResults": limit}
    tok = str(args.get("page_token") or "").strip()
    if tok:
        params["pageToken"] = tok
    got = await gauth.call("GET", f"{API}/messages", params=params)
    ids = [str(m.get("id")) for m in (got.get("messages") or [])
           if isinstance(m, dict) and m.get("id")]
    if not ids:
        return f'no messages match "{q}"'
    sem = asyncio.Semaphore(_SEM)
    metas = await asyncio.gather(*[_one_meta(i, sem) for i in ids])
    est = got.get("resultSizeEstimate")
    head = (f'{len(ids)} message{"" if len(ids) == 1 else "s"} for "{q}"'
            + (f" (about {est} match)" if isinstance(est, int) and est > len(ids)
               else "") + ":")
    from . import tools as _t
    lines = [head]
    recs = []
    for meta in metas:
        mid = str(meta.get("id") or "")
        frm = _header(meta, "From") or "(from unknown)"
        subj = _header(meta, "Subject") or "(no subject)"
        # THE SENDER AND THE SUBJECT ARE THE WORLD'S (12-17). mail_read
        # wrapped the body and this did not wrap the two fields an injected
        # email is made of. The record is one line, so the whole record is
        # wrapped rather than half a sentence: the time and the ids ride
        # inside with it, and the count, the query and the page token stay
        # outside because they are ours.
        recs.append(f"- {_when(meta, ctx)} | {frm} | {subj} | id={mid} "
                    f"thread={meta.get('threadId', '')}")
    if recs:
        lines.append(_t.wrap_untrusted("\n".join(recs),
                                       f"mail search for {q}"[:120]))
    if got.get("nextPageToken"):
        lines.append(f"more: page_token={got['nextPageToken']}")
    return "\n".join(lines)


# ---------- read ----------

async def mail_read(args, ctx, app=None) -> str:
    gauth.require()
    mid = str(args.get("message_id") or "").strip()
    if not mid:
        raise MailError("mail_read needs message_id (from mail_search).")
    msg = await gauth.call("GET", f"{API}/messages/{mid}",
                           params={"format": "full"})
    text, used_html = _body_of(msg)
    atts: list = []
    _attachments(msg.get("payload") or {}, atts)
    labels = ", ".join(msg.get("labels") or []) or "none"
    head = [f"From: {_header(msg, 'From') or 'unknown'}",
            f"To: {_header(msg, 'To') or 'unknown'}"]
    cc = _header(msg, "Cc")
    if cc:
        head.append(f"Cc: {cc}")
    head += [f"Date: {_header(msg, 'Date') or _when(msg, ctx)}",
             f"Subject: {_header(msg, 'Subject') or '(no subject)'}",
             f"Labels: {labels}"]
    if atts:
        head.append("Attachments: " + "; ".join(atts[:10]))
    body = (text or "").strip() or str(msg.get("snippet") or "")
    cut = ""
    if len(body) > BODY_CAP:
        cut = (f"\n[... {len(body) - BODY_CAP} more characters of the body "
               "not shown]")
        body = body[:BODY_CAP]
    if used_html:
        head.append("(the message had no plain-text part; this is its HTML "
                    "read as text)")
    out = "\n".join(head) + "\n\n" + body + cut
    from . import tools as _t
    return _t.wrap_untrusted(out, f"gmail message {mid}")


# ---------- compose (ported: gmail_helpers._prepare_gmail_message) ----------

def _reply_subject(subject: str, in_reply_to: str | None) -> str:
    s = (subject or "").strip()
    if not in_reply_to or re.match(r"(?i)^\s*re\s*:", s):
        return s
    return f"Re: {s}" if s else "Re:"


def _id_chain(value: str) -> list:
    ids = re.findall(r"<[^>]+>", value or "")
    return ids or [w for w in (value or "").split() if w]


def build_raw(*, to: str, subject: str, body: str, cc: str = "",
              bcc: str = "", in_reply_to: str = "",
              references: str = "", sender: str = "") -> str:
    """The RFC822 message, base64url encoded the way Gmail's send wants it."""
    msg = EmailMessage(policy=SMTP)
    msg["Subject"] = subject or ""
    if sender:
        msg["From"] = formataddr(("", sender)) if "@" in sender else sender
    if to:
        msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(body or "")
    # an HTML alternative is what most recipients read; the plain part above
    # is what a text-only client shows, so both carry the same words
    escaped = html_mod.escape(body or "").replace("\n", "<br>\n")
    msg.add_alternative(f"<div>{escaped}</div>", subtype="html")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


async def _reply_context(reply_to: str) -> dict:
    """Subject, In-Reply-To, References and threadId for answering a message."""
    orig = await gauth.call(
        "GET", f"{API}/messages/{reply_to}",
        params={"format": "metadata",
                "metadataHeaders": ["Message-ID", "References", "Subject",
                                    "From", "To"]})
    mid = _header(orig, "Message-ID")
    chain = _id_chain(_header(orig, "References"))
    if mid and mid not in chain:
        chain.append(mid)
    return {"subject": _reply_subject(_header(orig, "Subject"), mid or "x"),
            "in_reply_to": mid,
            "references": " ".join(chain),
            "thread_id": str(orig.get("threadId") or ""),
            "from": _header(orig, "From")}


async def _compose(args, ctx) -> tuple:
    to = str(args.get("to") or "").strip()
    subject = str(args.get("subject") or "").strip()
    body = str(args.get("body") or "")
    reply_to = str(args.get("reply_to") or "").strip()
    in_reply_to = references = thread_id = ""
    if reply_to:
        rc = await _reply_context(reply_to)
        subject = subject or rc["subject"]
        in_reply_to, references = rc["in_reply_to"], rc["references"]
        thread_id = rc["thread_id"]
        to = to or rc["from"]
    if not to:
        raise MailError("no recipient: give 'to' (or 'reply_to' with a "
                        "message id from mail_search).")
    if "@" not in to:
        raise MailError(f"{to!r} is not an email address. Ask which address "
                        "to send to; do not guess one.")
    if not subject:
        raise MailError("no subject. Give one, or use reply_to so the "
                        "original subject is kept.")
    if not body.strip():
        raise MailError("the body is empty; nothing would be sent.")
    raw = build_raw(to=to, subject=subject, body=body,
                    cc=str(args.get("cc") or "").strip(),
                    bcc=str(args.get("bcc") or "").strip(),
                    in_reply_to=in_reply_to, references=references)
    return raw, to, subject, thread_id


async def mail_draft(args, ctx, app=None) -> str:
    gauth.require()
    raw, to, subject, thread_id = await _compose(args, ctx)
    body: dict = {"message": {"raw": raw}}
    if thread_id:
        body["message"]["threadId"] = thread_id
    got = await gauth.call("POST", f"{API}/drafts", json=body)
    did = got.get("id", "")
    checked = await _draft_is_there(did)
    return (f'draft saved to {to} with subject "{subject}" (draft id '
            f'{did or "?"}).{checked} Nothing was sent: it is in Gmail under '
            "Drafts until he sends it.")


async def _draft_is_there(did: str) -> str:
    """A draft id is what Google accepted, not proof the draft is readable
    with the words he will send. One read back says which it is."""
    if not did:
        return " Google returned no draft id, so it is not in Drafts."
    try:
        got = await gauth.call("GET", f"{API}/drafts/{did}",
                               params={"format": "minimal"})
    except gauth.GoogleError as e:
        return (f" Reading it back failed ({e.msg}), so I cannot confirm the "
                "draft is in Drafts.")
    if got.get("id"):
        return " It reads back from Drafts."
    return " Drafts does not list it, so check before relying on it."


async def _verify_sent(mid: str) -> tuple:
    """(confirmed, the sentence) for a send Gmail accepted.

    The send is verified, not assumed: a message id is what Google accepted,
    and Sent is where it has to be for him to trust it. The flag is what the
    caller's own sentence is built from, so "sent" can print only where the
    check found it (12-19)."""
    if not mid:
        return False, (" It returned no message id, so check Sent before "
                       "sending again.")
    try:
        got = await gauth.call("GET", f"{API}/messages/{mid}",
                               params={"format": "minimal"})
    except gauth.GoogleError as e:
        return False, (f" Reading it back failed ({e.msg}); check Sent "
                       "before sending again.")
    labels = got.get("labels") or []
    if "SENT" in labels:
        return True, f" Verified: it is in Sent (id {mid})."
    return False, (f" It is not in Sent (labels: "
                   f"{', '.join(labels) or 'none'}), so check Gmail before "
                   "sending again.")


def _record_sent(ctx, app, mid: str) -> None:
    """The row a verified send writes for itself (#289, one door over, 12-20).

    The tool call's own audit row is ok for every result that is not an error
    prefix, so the row for an accepted-but-unconfirmed send is ok too - and
    with `mail_send` in SEND_ACTS that row backed "Sent it to Ana" for a
    message Gmail never confirmed. This row is written only where Sent has
    the message, keyed the way the claim check looks it up: the message the
    turn answers on the front, the task id in a worker.
    """
    from . import verify as _vf
    store = getattr(ctx, "store", None) or getattr(app, "store", None)
    task_id = getattr(ctx, "task_id", None)
    msg_id = None if task_id is not None \
        else getattr(app, "_current_msg_id", None)
    _vf.record_send(store, _vf.SEND_CONFIRMED, f"channel=gmail gmail={mid}",
                    task_id=task_id, msg_id=msg_id)


async def mail_send(args, ctx, app=None) -> str:
    gauth.require()
    draft_id = str(args.get("draft_id") or "").strip()
    if draft_id:
        # send the draft he was shown, not a second composition of the same
        # args: a draft-then-send that recomposes can send something he never
        # read (the fields may have moved between the two calls)
        got = await gauth.call("POST", f"{API}/drafts/send",
                               json={"id": draft_id})
        mid = got.get("id", "")
        to = subject = ""
    else:
        raw, to, subject, thread_id = await _compose(args, ctx)
        body: dict = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        got = await gauth.call("POST", f"{API}/messages/send", json=body)
        mid = got.get("id", "")
    # THE RESULT WORD WAITS FOR THE CHECK (12-19). This said "sent to <to>"
    # first and then appended the verdict, so the one word he reads as the
    # answer was printed on a call whose own next sentence said it could not
    # confirm the message went. Now the lead is what is known - Gmail accepted
    # the request, with the id when it gave one - and "sent" prints only in
    # the branch where Sent has it.
    confirmed, verdict = await _verify_sent(mid)
    if confirmed:
        # THE ACT THE CLAIM CHECK READS CARRIES THE OUTCOME (#289's pattern).
        # Written here and nowhere else, so no other outcome of this tool can
        # back the word sent.
        _record_sent(ctx, app, mid)
    if draft_id:
        return (f"sent the saved draft (draft {draft_id}, message id "
                f"{mid or '?'})." + verdict)
    if confirmed:
        return (f'sent to {to}: "{subject}" (message id {mid}).' + verdict)
    return (f'Gmail accepted the request for {to} ("{subject}"'
            + (f", message id {mid}" if mid else "")
            + "), but I cannot confirm it went." + verdict)


# ---------- setup / status ----------

async def status() -> str:
    """One line for the doctor and for a tool that finds no credential."""
    miss = gauth.missing()
    if miss:
        return gauth.setup_hint()
    try:
        prof = await gauth.call("GET", f"{API}/profile")
    except gauth.GoogleError as e:
        return f"Google mail is not working: {e.msg}"
    return (f"mail works for {prof.get('emailAddress', 'the account')} "
            f"({prof.get('messagesTotal', '?')} messages).")
