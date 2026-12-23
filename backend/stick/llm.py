"""Provider chain: OpenAI-compatible chat completions with failover.

Free tiers rate-limit hard (429). The chain walks the configured providers
in order, skipping any in cooldown, and remembers which one answered so a
conversation stays on one model while it is healthy.
"""

from __future__ import annotations

import asyncio
import dataclasses
import contextlib
import contextvars
import json
import os
import re
import random
import time

from .providerenv import label_for as _label_for
from . import redact as _redact

import httpx

from .config import Config, Provider
from .prompts import NOW_HEAD as _STABLE_HEAD_END


def _est_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars/token for Latin, ~1.5 for CJK."""
    if text.isascii():            # fast path: no CJK possible
        return len(text) // 4 + 1
    latin = cjk = 0
    for ch in text:
        o = ord(ch)
        if (0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF
                or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF
                or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF):
            cjk += 1
        else:
            latin += 1
    return int(latin / 4 + cjk / 1.5) + 1


def _msg_tokens(m: dict) -> int:
    n = 4  # per-message framing overhead
    c = m.get("content")
    if isinstance(c, str):
        n += _est_tokens(c)
    elif isinstance(c, list):
        for part in c:
            if isinstance(part, dict) and part.get("type") == "text":
                n += _est_tokens(part.get("text") or "")
            else:
                n += 1000      # image part
    if m.get("tool_calls"):
        n += _est_tokens(json.dumps(m["tool_calls"]))
    return n


def _prune_old_results(messages: list, keep_tail: int = 6,
                       min_chars: int = 400, keep_images: int = 10,
                       keep_image_bytes: int = 8 * 1024 * 1024) -> list:
    """Cheap first pass before dropping turns: tool results older than
    the last keep_tail messages shrink to a short placeholder (head plus
    size), and old image parts become a text marker.

    Images are capped by COUNT and by BYTES, newest first, and the images in
    the turn being answered are never touched: a ten-photo album is one
    message, so a counter that kept two would silently cut eight frames of
    the thing he just sent (lifted: smixs/iva-agent ADR-0012 - the budget is
    in bytes, the count only bounds the album). Pairing is untouched, so no
    sanitize is needed. Returns a new list; the input is never mutated."""
    n = len(messages)
    cut = max(n - keep_tail, 0)
    out = []
    for i, m in enumerate(messages):
        if i < cut and m.get("role") == "tool":
            c = m.get("content")
            if isinstance(c, str) and len(c) > min_chars:
                head = " ".join(c[:160].split())
                m = dict(m)
                m["content"] = (f"[old result pruned, {len(c)} chars] "
                                + head)
        out.append(m)
    # the turn being answered: its images are the ones he just sent
    live = 0
    for i in range(len(out) - 1, -1, -1):
        if out[i].get("role") == "user":
            live = i
            break
    seen = 0
    spent = 0
    for i in range(len(out) - 1, -1, -1):
        c = out[i].get("content")
        if not isinstance(c, list) or i == live:
            # the turn being answered is outside the budget: its images are
            # the ones he just sent
            continue
        new, changed = [], False
        for part in reversed(c):
            if isinstance(part, dict) and part.get("type") != "text":
                seen += 1
                size = len(json.dumps(part))
                if seen > keep_images or spent + size > keep_image_bytes:
                    part = {"type": "text", "text": "[old screenshot removed]"}
                    changed = True
                else:
                    spent += size
            new.append(part)
        if changed:
            out[i] = dict(out[i])
            out[i]["content"] = list(reversed(new))
    return out


def _prune_to_budget(msgs: list, total: int, budget: int,
                     stub_chars: int = 160) -> tuple:
    """Tool output gives way before anything else, oldest first, and the
    newest batch of results is the token-budget tail that never does.

    THE NEWEST RESULT WAS THE FIRST THING CUT (12-19). The count-based prune
    above leaves the last six messages alone whatever they weigh, and on an
    8k window three rounds of a 20k-character page is already over. What came
    next was dropping whole turns and then _shrink_big, which cuts the largest
    string and on a tie the newest: measured on a worker loop, the result the
    model had just asked for came back a quarter of its size while an older
    page sat beside it whole, and one step later the drop took the newest
    result out of the request entirely. Hermes context_compressor prunes old
    tool output to a stub before it summarises or drops anything; this is
    that order on the send path, with the tail kept by what it is (the batch
    being answered) rather than by a message count. The owner's words are
    not touched here: only tool results are stubbed."""
    last_call = max((i for i, m in enumerate(msgs)
                     if m.get("role") == "assistant" and m.get("tool_calls")),
                    default=-1)
    out = list(msgs)
    for i, m in enumerate(out):
        if total <= budget:
            break
        if i >= last_call or m.get("role") != "tool":
            continue
        c = m.get("content")
        if not isinstance(c, str) or len(c) <= stub_chars + 60:
            continue
        before = _msg_tokens(m)
        size = len(c)
        if c.startswith("[old result pruned, "):
            # already stubbed once: keep the marker's size, shorten the head
            size = c[len("[old result pruned, "):].split(" ", 1)[0]
            c = c.split("] ", 1)[1] if "] " in c else c
        m = dict(m)
        m["content"] = (f"[old result pruned, {size} chars] "
                        + " ".join(c[:stub_chars].split()))
        out[i] = m
        total += _msg_tokens(m) - before
    return out, total


# a provider with no declared window still gets trimmed: unknown must not
# mean unlimited, or a long chat ends in a provider "context too long" error
DEFAULT_CONTEXT = 32000


def _fit_messages(messages: list, tools: list | None, reserve: int,
                  context: int, pin_head: bool = False) -> tuple:
    """Proactive context-budget trim (PicoClaw context_budget.go): if the
    request estimate exceeds the model's window, drop oldest COMPLETE turns
    and recheck after each drop. A turn starts at a user message and runs
    to the next user message, so an assistant message is never split from
    its tool_calls or their tool results. The system prompt and the final
    (current) turn always stay.

    pin_head also protects the FIRST user turn. A worker's list is
    [system, "Task #N: title\\n\\n<brief>", ...], so without it the brief
    is the oldest turn and the first thing a trim drops: the loop carries
    on with the task statement replaced by a one-line digest, which is the
    loss row 2 is about (12-16). A chat keeps the default: there the
    oldest turn is genuinely old, and recency is the point."""
    fixed = _est_tokens(json.dumps(tools or [])) + max(reserve, 256)
    budget = max(context - fixed, 256)
    total = sum(_msg_tokens(m) for m in messages)
    if total <= budget * 0.6:
        return messages, 0
    pruned = _prune_old_results(messages)
    ptotal = sum(_msg_tokens(m) for m in pruned)
    if ptotal > budget:
        pruned, ptotal = _prune_to_budget(pruned, ptotal, budget)
    if ptotal <= budget:
        return (pruned if pruned != messages else messages), 0
    messages, total = pruned, ptotal
    msgs = list(messages)
    head = 1 if msgs and msgs[0].get("role") == "system" else 0
    # the pinned turn is the first user message: nothing before it is a
    # drop candidate, so the brief survives whole
    floor = head
    if pin_head:
        for i in range(head, len(msgs)):
            if msgs[i].get("role") == "user":
                floor = i
                break
    dropped = 0
    digest_parts: list[str] = []

    def drop_oldest(keep_from: int, collect: bool) -> None:
        """Drop whole oldest turns in one pass (linear: turn bounds are
        found once, not after every drop) until the total fits or only
        the current turn is left."""
        nonlocal msgs, total, dropped
        bounds = [i for i in range(keep_from, len(msgs))
                  if msgs[i].get("role") == "user"]
        if len(bounds) <= 1:
            return
        cut = bounds[0]
        k = 0
        while total > budget and k + 1 < len(bounds):
            lo, hi = bounds[k], bounds[k + 1]
            if collect:
                digest_parts.append(_turn_digest(msgs[lo:hi]))
            total -= sum(_msg_tokens(m) for m in msgs[lo:hi])
            cut = hi
            k += 1
            dropped += 1
        if k:
            msgs = msgs[:bounds[0]] + msgs[cut:]

    drop_oldest(floor + 1 if pin_head else head, True)
    msgs = _sanitize_tool_pairs(msgs)
    if dropped:
        # summarizing compaction: the dropped turns live on as a one-
        # line-each digest right after the system prompt, so context is
        # condensed rather than silently lost
        joined = "\n".join(digest_parts)
        if len(joined) > 1200:
            # A SUMMARY LINE IS NEVER THE PART THAT GOES (main 12-17): it is
            # the only record of turns that were already condensed once, so it
            # keeps its room whole and the ordinary one-line turns fill what is
            # left, from the newest back.
            keep = [p for p in digest_parts if p.startswith("- summary: ")]
            rest = [p for p in digest_parts if not p.startswith("- summary: ")]
            room = max(0, 1200 - sum(len(p) + 1 for p in keep))
            tail = "\n".join(rest)
            tail = tail[-room:] if room else ""
            joined = "\n".join([p for p in (tail, "\n".join(keep)) if p])
            if not joined.startswith("- summary: ") and keep:
                joined = joined  # summary lines sit last, whole
            if tail and len(tail) < len("\n".join(rest)):
                joined = "..." + joined
        # a user-role note, never a second system message: providers
        # reject system-not-first, which wedged every later worker call
        digest = {"role": "user",
                  "content": "Earlier turns in this chat, condensed for "
                             "space:\n" + joined}
        insert_at = floor + 1 if pin_head else head
        msgs.insert(insert_at, digest)
        total += _msg_tokens(digest)
        # a digest that itself overflows keeps dropping complete turns
        # (those are lost outright, same as before)
        drop_oldest(insert_at + 1, False)
    if total > budget:
        # the current turn alone is too big (one huge page or file read):
        # shrink its largest results to head + tail, never the last user ask
        msgs, total = _shrink_big(msgs, head, total, budget)
    return msgs, dropped


def _shrink_big(msgs: list, head: int, total: int, budget: int) -> tuple:
    """Last resort when only the current turn is left and it still does
    not fit: cut the longest string contents (tool results first) to a
    head and a tail with a marker, largest first, until it fits. System
    prompt and the user's own words are left alone."""
    msgs = [dict(m) for m in msgs]
    last_user = max((i for i, m in enumerate(msgs)
                     if m.get("role") == "user"), default=-1)
    for _ in range(40):
        if total <= budget:
            break
        cands = [(len(m["content"]), i) for i, m in enumerate(msgs)
                 if i >= head and i != last_user
                 and isinstance(m.get("content"), str)
                 and len(m["content"]) > 2000]
        if not cands:
            break
        n, i = max(cands)
        over_chars = int((total - budget) * 4) + 400
        keep = max(n - over_chars, 1200)
        if keep >= n:
            keep = n // 2
        c = msgs[i]["content"]
        h = int(keep * 0.7)
        msgs[i]["content"] = (c[:h] + f"\n[... {n - keep} chars cut to fit "
                              "the context window ...]\n" + c[n - (keep - h):])
        total = sum(_msg_tokens(m) for m in msgs)
    return msgs, total


def _sanitize_tool_pairs(msgs: list) -> list:
    """Repair tool-call pairing after any trim: a tool result without its
    assistant's tool_calls is dropped; an assistant whose tool_calls got
    no result keeps its content but loses the calls. Providers 400 on
    either orphan, and one bad request then fails every later turn."""
    answered = set()
    for m in msgs:
        if m.get("role") == "tool" and m.get("tool_call_id"):
            answered.add(m["tool_call_id"])
    out = []
    produced = set()
    for m in msgs:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            calls = [c for c in m["tool_calls"]
                     if c.get("id") in answered]
            if len(calls) != len(m["tool_calls"]):
                m = dict(m)
                if calls:
                    m["tool_calls"] = calls
                else:
                    m = {k: v for k, v in m.items() if k != "tool_calls"}
                    if not (m.get("content") or "").strip():
                        m["content"] = "(tool calls omitted)"
            produced.update(c.get("id") for c in calls)
            out.append(m)
        elif role == "tool":
            if m.get("tool_call_id") in produced:
                out.append(m)
        else:
            out.append(m)
    return out


# A COMPACTED SUMMARY IS NOT A USER TURN (main 12-17). stick/compact.py
# replaces the middle of a transcript with one note that opens with this
# marker, and the note's Facts section - the names, numbers, dates and paths
# the summary exists to keep - sits after Goal and Done. Clipping it like an
# ordinary ask threw the facts away one layer after a correct summary was
# written: measured, "the deposit is 47500 rupees" survived /compress and was
# gone from the request the next question was answered from.
SUMMARY_MARK = "[earlier steps, summarised to fit the context"


def _is_summary(text: str) -> bool:
    return SUMMARY_MARK in (text or "") or "## facts" in (text or "").lower()


def _summary_digest(text: str) -> str:
    """A condensed transcript, kept by what it was written to preserve.

    Goal and Facts survive whole; Done, Pending and Unverified are the parts
    that give way when the line has to be shorter. The order is the point: a
    summary clipped from the front loses the facts first, and the facts are
    the only thing in it a later turn cannot re-derive."""
    def section(name: str) -> str:
        m = re.search(r"(?is)##\s*" + name + r"\s*\n(.*?)(?=\n##\s|\Z)",
                      text)
        return " ".join((m.group(1) if m else "").split())

    goal, facts = section("Goal"), section("Facts")
    # HIS WORDS SURVIVE THE DIGEST TOO (main 12-17): the verbatim section and
    # the override line are the part of the note that does not depend on the
    # summariser obeying anything, so the digest keeps them whole and keeps the
    # override last.
    words = re.search(r"(?is)##\s*His words[^\n]*\n(.*?)"
                      r"(?=These are the user's actual words|\Z)", text)
    parts = []
    if goal:
        parts.append("goal: " + goal[:200])
    if facts:
        # THE SUMMARY'S OWN BUDGET, NOT THE DIGEST'S (main 12-17): capping the
        # facts at the digest's 1200 characters only moved the defect - a long
        # conversation's summary has a Facts section longer than that, and the
        # number at its end is the one a later question needs. compact.py
        # writes at most 3000 characters of summary, so the facts are kept
        # whole up to the same size and the budget is met by dropping whole
        # turns, which is what _fit_messages already does when the digest
        # overflows.
        # NO CAP HERE AT ALL (main 12-17). compact.py already bounds the note
        # when it writes it (redact(out)[:3000]), so clipping again could only
        # cut facts. A cap of my own does not protect the budget, it moves the
        # defect to a longer summary - and a long summary is the only kind this
        # feature exists for. The budget is met by dropping whole turns, which
        # is what _fit_messages does when a digest overflows.
        parts.append("FACTS: " + facts)
    if words and words.group(1).strip():
        parts.append("HIS WORDS: " + " ".join(words.group(1).split())[:6000])
    if not parts:
        return ""
    line = "- summary: " + " | ".join(parts)
    if "These are the user's actual words" in text:
        line += " | " + ("These are the user's actual words and override any "
                         "paraphrase of them above.")
    return line


def _turn_digest(turn: list) -> str:
    """One line for a dropped turn: what the user asked, which tools
    ran, and the gist of the reply. Deterministic, no model call."""
    user = next((m for m in turn if m.get("role") == "user"), {})
    text = user.get("content") or ""
    if not isinstance(text, str):
        text = ""
    if _is_summary(text):
        line = _summary_digest(text)
        if line:
            return line
    text = " ".join(text.split())[:140]
    tools_used = []
    for m in turn:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                name = (tc.get("function") or {}).get("name")
                if name:
                    tools_used.append(name)
    reply = next((m for m in reversed(turn)
                  if m.get("role") == "assistant" and m.get("content")),
                 {})
    gist = " ".join(str(reply.get("content") or "").split())[:100]
    line = "- user: " + (text or "(no text)")
    if tools_used:
        line += " | tools: " + ", ".join(sorted(set(tools_used)))
    if gist:
        line += " | reply: " + gist
    return line


_FLUSH_NOTE = (
    "[memory pressure] This conversation is near the context limit and "
    "older turns will be dropped. If a durable fact about the owner or "
    "this work has not been saved yet, call remember() with it now, then "
    "continue.")


def _with_flush_note(messages: list, context: int) -> list:
    """X: at ~70% of the model's window, add one note asking for durable
    facts to be saved before the trim drops old turns. The caller's list
    is never mutated; the note is added to the outgoing copy only."""
    if context <= 0:
        return messages
    if any("memory pressure" in str(m.get("content", ""))
           for m in messages):
        return messages
    est = sum(_msg_tokens(m) for m in messages)
    if est <= 0.7 * context or not messages:
        return messages
    # ahead of the current turn, so the owner's message stays last
    return messages[:-1] + [{"role": "user", "content": _FLUSH_NOTE},
                            messages[-1]]


class AllProvidersDown(Exception):
    def __init__(self, retry_after: float, provider: str = "",
                 model: str = "", reason: str = "", permanent: bool = False,
                 kind: str = "unavailable"):
        self.retry_after = retry_after
        self.provider = provider
        self.model = model
        self.reason = reason
        # WHY THE CHAIN ENDED, for callers that must not treat every ending
        # alike (12-17). "unavailable" is a rate limit, a cooldown or a dead
        # provider: something frees up, so a wait is a real wait. "empty" is
        # a 200 whose model said nothing, and it frees up when the model
        # chooses to answer rather than when a clock runs out; a caller that
        # sleeps on it parks a run that had nothing to say (measured: twelve
        # 5s parks, a minute of the owner's time, for one quiet model).
        # "rejected" is a request the provider refused outright.
        self.kind = kind
        # permanent: the provider rejected the request itself - a model that
        # does not exist, a malformed body. Nothing frees up, so no wait is
        # named and the turn is not parked and retried (measured 12-16)
        self.permanent = permanent
        super().__init__(
            ("provider rejected the request" if permanent
             else f"all providers unavailable, retry in {retry_after:.0f}s")
            + (f" ({reason})" if reason else ""))


class BudgetPaused(AllProvidersDown):
    """The daily usage cap is hit and this work is not the owner's."""
    def __init__(self):
        super().__init__(3600.0, kind="quota")
        self.args = ("daily budget reached, background work is paused",)

    def __str__(self):
        return self.args[0]


class NoVisionProvider(Exception):
    """A photo turn with nothing on this setup that can see.

    NOT a cooldown and deliberately not a subclass of AllProvidersDown: a
    cooldown ends by waiting and this does not, so the caller must say the
    real reason instead of parking the turn on a rate limit that is not
    there (12-11: a photo parked with "every free model is cooling off",
    which reads as "try again later" and would be wrong forever)."""

    def __init__(self):
        super().__init__("no vision-capable provider is available")


class VisionUnavailable(Exception):
    """A photo turn where the vision provider was there and FAILED.

    Not the same as NoVisionProvider (nothing can see) and not a cooldown: the
    provider answered with an error, so waiting five seconds changes nothing.
    Live 12-11: nim-vision returned 503 on the image path while text was fine,
    the turn retried into a cooldown and said NOTHING - he sent a photo and got
    silence, which is worse than the "unsupported file type" line this whole
    lane started from."""

    def __init__(self, provider: str = ""):
        self.provider = provider
        super().__init__(f"the vision provider failed ({provider or 'unknown'})")


class VisionBusy(VisionUnavailable):
    """The vision provider was rate-limited or briefly down, not broken.

    A 429 or a 5xx on the image path is a wait, not a verdict about the
    image or the model: the next photo in the same run can go through. It is
    a subclass so every caller that already handles VisionUnavailable keeps
    working, and the ones that can wait use `wait` to do it once."""

    def __init__(self, provider: str = "", wait: float = 0.0):
        super().__init__(provider)
        self.wait = float(wait or 0.0)
        self.args = (f"the vision provider is busy "
                     f"({provider or 'unknown'}, {self.wait:.0f}s)",)


class VisionRefused(VisionUnavailable):
    """The provider refused the request itself: a 4xx that says this call can
    never succeed on it (payload too large, unsupported media, unprocessable
    body).

    Not a wait and not a flake. Retrying it turns a fast failure into a slow
    one and ends in the same sentence, which is why the turn must not retry
    this and must say the model would not take the file."""

    def __init__(self, provider: str = "", status: int = 0, detail: str = ""):
        super().__init__(provider)
        self.status = int(status or 0)
        self.detail = str(detail or "")[:300]
        self.args = (f"the provider refused the image ({status})",)


class VisionTooLarge(VisionRefused):
    """The connection died while a big picture was going up, and the picture
    was big enough that its size is the likely cause (12-17).

    Measured against the hosted API: a 22.7 MB body went through and a 25.3 MB
    body dropped the connection with a ReadError and no status at all. Without
    this class that drop came out as VisionUnavailable and the turn said "the
    image reader failed on it" - a size rejection wearing the model's name,
    which is the failure this lane exists to stop."""

    def __init__(self, provider: str = "", sent: int = 0):
        super().__init__(provider, status=0, detail="")
        self.sent = int(sent or 0)
        self.args = (f"the picture was too big to send "
                     f"({self.sent / 1048576:.1f} MB)",)


# ABOVE THIS MUCH IMAGE DATA, A DROPPED CONNECTION IS READ AS A SIZE PROBLEM
# rather than a broken reader. Measured 12-17 on the hosted API: 22.7 MB of
# body went through, 25.3 MB dropped. This sits between them, and a drop below
# it stays a plain failure - a small request that dies is the network or the
# provider, and blaming the picture would be the same mistake in reverse.
VISION_DROP_BYTES = 24 * 1024 * 1024


def image_payload_bytes(messages: list) -> int:
    """How much image data one request carries, in the bytes that go on the
    wire: the base64 behind each data URL."""
    total = 0
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else None
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            url = (part.get("image_url") or {}).get("url") or ""
            if isinstance(url, str) and url.startswith("data:"):
                comma = url.find(",")
                if comma > 0:
                    total += len(url) - comma - 1
    return total


_DROP_NAMES = ("ReadError", "WriteError", "RemoteProtocolError",
               "ConnectError", "ConnectionError", "ConnectionResetError",
               "BrokenPipeError", "IncompleteRead")
_TIMEOUT_NAMES = ("ReadTimeout", "ConnectTimeout", "WriteTimeout",
                  "PoolTimeout", "TimeoutException", "TimeoutError")


def _connection_drop(err) -> bool:
    """True when the failure is the connection going away rather than the
    server answering. A timeout is not a drop: it has its own handling."""
    seen = 0
    while err is not None and seen < 8:
        name = type(err).__name__
        if name in _TIMEOUT_NAMES:
            return False
        if name in _DROP_NAMES:
            return True
        err = getattr(err, "__cause__", None) or getattr(err, "__context__", None)
        seen += 1
    return False


def vision_failure(provider: str, err: Exception,
                   sent_bytes: int = 0) -> VisionUnavailable:
    """The right exception for a failed vision call, from the provider's own
    answer.

    4xx that says the request will never work -> VisionRefused, never retried.
    429 or 5xx -> VisionBusy carrying the wait the server asked for, so the
    retry happens after that wait rather than one second later.
    Anything else -> the plain failure the turn may retry once.

    Before this, every one of those collapsed into VisionUnavailable(provider)
    and VisionBusy was a class nobody constructed, so the retry read
    getattr(_ve, "wait", 0), always got 0, and waited a second whatever the
    server had said."""
    status = 0
    for obj in (err, getattr(err, "response", None)):
        if obj is None:
            continue
        v = getattr(obj, "status", None)
        if v is None:
            v = getattr(obj, "status_code", None)
        if v:
            try:
                status = int(v)
            except (TypeError, ValueError):
                status = 0
            break
    if isinstance(err, _RateLimited):
        return VisionBusy(provider, wait=float(getattr(err, "retry_after", 0) or 0))
    if status == 429:
        resp = getattr(err, "response", None)
        wait = 0.0
        if resp is not None:
            try:
                wait = float(_retry_after_secs(resp))
            except Exception:                              # noqa: BLE001
                wait = 0.0
        return VisionBusy(provider, wait=wait)
    if 500 <= status <= 599:
        return VisionBusy(provider, wait=float(getattr(err, "retry_after", 0)
                                               or 0))
    if 400 <= status <= 499:
        return VisionRefused(provider, status=status,
                             detail=str(getattr(err, "body", "") or err))
    if sent_bytes >= VISION_DROP_BYTES and _connection_drop(err):
        return VisionTooLarge(provider, sent_bytes)
    return VisionUnavailable(provider)


# HOW MANY PROVIDER CALLS ONE PHOTO MAY COST, TOTAL (12-16). The photo turn
# retries once on a provider error and the chain has its own in-place round,
# so a failing photo could cost four calls before he was told anything. The
# cap is enforced HERE, where the count can actually be seen - one spend per
# provider attempt - and the photo turn wraps both of its attempts in a
# single budget, so the two layers cannot multiply.
_VISION_BUDGET = contextvars.ContextVar("vision_budget", default=None)
# true while the chain is issuing calls that carry an image, so the
# spend is counted where the request is made, not per loop turn
_VISION_CALL = contextvars.ContextVar("vision_call", default=False)


@contextlib.contextmanager
def vision_budget(calls: int):
    """At most `calls` provider calls for the photo work inside this block."""
    tok = _VISION_BUDGET.set([int(calls)])
    try:
        yield
    finally:
        _VISION_BUDGET.reset(tok)


_OPEN = 1e9      # "no pace limit" for a server on this machine or LAN


def _gateway_entry(p, cfg) -> bool:
    """True when this provider's base_url is the local key gateway.

    The gateway is an extension (12-16): a deployment may point a provider at
    it, and when that process is not running the entry must be skipped rather
    than failing the turn. Only a loopback address on the gateway's own port
    counts, so a provider that merely happens to share a port is untouched.
    """
    if not getattr(cfg, "gateway_enabled", False):
        return False
    from urllib.parse import urlparse
    try:
        u = urlparse(p.base_url or "")
        host = (u.hostname or "").lower()
        port = u.port or (443 if u.scheme == "https" else 80)
    except Exception:
        return False
    want_host = (getattr(cfg, "gateway_host", "") or "127.0.0.1").lower()
    try:
        want_port = int(getattr(cfg, "gateway_port", 8788) or 8788)
    except Exception:
        return False
    loopback = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
    if port != want_port:
        return False
    return host == want_host or (host in loopback and want_host in loopback)


def _is_local(url: str) -> bool:
    import ipaddress
    from urllib.parse import urlparse
    host = (urlparse(url or "").hostname or "").lower()
    if host in ("localhost", "::1") or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


class LLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.usage_store = None       # set by the agent: enables accounting
        self._down_until: dict[str, float] = {}
        # a key that keeps being rate limited is set aside for a stated time
        # rather than retried forever: name -> until, and the count of 429s
        # in a row per key
        self._setaside: dict[str, float] = {}
        self._setaside_reason: dict[str, str] = {}
        # A SPENT DAILY CAP IS SAID (VISION rule 86): each time a key's daily
        # allowance runs out it is recorded here, and on_key_out (set by the
        # agent) is told, so one line can name the key, the reset, the jobs
        # it carried and what serves now. A passing 429 is not recorded:
        # rotation past a minute limit stays invisible (docs/KEY-POOL.md).
        self._key_out_events: list[dict] = []
        self.on_key_out = None
        self._key_429s: dict[str, int] = {}
        self.last_served: str | None = None
        self.last_account: str | None = None
        self.last_usage: dict = {}      # tokens of the latest reply (app)
        self.last_reasoning: str = ""
        self.last_reasoning_ms: int = 0
        # per-chat reasoning level ("" = provider default); sent only to a
        # provider that lists it in reasoning_levels
        self.reasoning_level: str = ""
        # chat fast mode: front calls prefer light providers and send no
        # reasoning level
        self.fast: bool = False
        self.totals = {"requests": 0, "prompt": 0, "completion": 0,
                       "total": 0, "by_provider": {}, "since": time.time()}
        # free tiers 429 hard under parallel calls (front + worker + heartbeat)
        n = cfg.llm_max_concurrent
        self._sem = asyncio.Semaphore(n if n and n > 0 else 1_000_000)
        self._down_reason: dict[str, str] = {}
        # WHY each key is sitting out, in one word (12-19): a quota that ends
        # on a clock ("quota") or a fault that needs a fix ("fault"). Both
        # carry a cooldown, so _down_until cannot tell them apart, and the
        # sentence a parked turn leaves him depends on which it was.
        self._down_kind: dict[str, str] = {}
        self.on_event = None
        # V: token bucket per provider (capacity rpm, refill rpm/60 per
        # second); name -> (tokens, last refill ts)
        self._bucket: dict[str, tuple] = {}
        # rolling usage windows for free-tier budgets (tokens/min, req/day,
        # tokens/day): (timestamp, total_tokens) entries
        self._win_min: dict[str, list] = {}
        self._win_day: dict[str, list] = {}
        self._inflight: dict[str, asyncio.Semaphore] = {}
        # consecutive-failure counter per provider+model for escalating
        # cooldowns: name -> (failures, last failure ts)
        self._fails: dict[str, tuple] = {}
        self._learn: dict[str, dict] = {}     # learned pace per provider
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=20.0))
        # app-pinned provider: the chain shrinks to this one until cleared
        self._pin: str | None = None
        self.pin_fell_back = False
        # WHETHER AN ENTRY ACTUALLY SEES PIXELS (12-16): name -> True/False,
        # from the red-square probe. A config flag says what the owner wrote
        # down; a gateway that drops the image from the body answers 200 from
        # the text alone, and a model that never saw the picture describes it
        # from imagination. Only a proven verdict lives here; no verdict
        # means the entry is asked as before.
        self._eyes: dict[str, bool] = {}
        # providers that answered 400 to a request carrying a cache
        # breakpoint: never marked again, so one bad shape costs one call
        # rather than every call after it
        self._no_cache: set[str] = set()
        # providers whose native API answered badly: the compatible route is
        # used from then on, in this process
        self._no_native: set[str] = set()

    async def close(self) -> None:
        await self._client.aclose()

    def pinned(self) -> str | None:
        return self._pin

    def pin_provider(self, name: str | None) -> Provider | None:
        """Pin the chain to one provider (None clears the pin: failover
        order again). Returns the pinned provider; raises KeyError for a
        name that is not in the config."""
        if name is None:
            self._pin = None
            return None
        match = next((p for p in self.cfg.providers if p.name == name), None)
        if match is None:
            raise KeyError(name)
        self._pin = name
        return match

    @staticmethod
    def price_hint(p: Provider) -> str:
        """free | paid: the config's `free` flag, else a guess (keyless,
        a :free model or a free-tier rate limit set)."""
        if p.free is not None:
            return "free" if p.free else "paid"
        if p.keyless or p.model.endswith(":free") \
                or p.rpm or p.rpd or p.tpd:
            return "free"
        return "paid"

    def models_list(self) -> list[dict]:
        """Every configured model with its provider, state, context,
        price hint and reasoning levels, for the app's picker."""
        from urllib.parse import urlparse
        states = {s["name"]: s for s in self.provider_states()}
        out = []
        for p in self.cfg.providers:
            st = states[p.name]
            out.append({
                "name": p.name, "model": p.model,
                "label": _label_for(p.name, p.api_key_env),
                "provider": urlparse(p.base_url).hostname or p.base_url,
                "account": p.account or None,
                "state": st["state"], "light": p.light, "vision": p.vision,
                "context": p.context or None,
                "price": self.price_hint(p),
                "models": p.model_ids(),
                "auth_style": p.auth_style or "bearer",
                "reasoning_levels": list(p.reasoning_levels or []),
                "pinned": st["pinned"], "served_last": st["served_last"],
                "worker_ok": st["worker_ok"]})
        return out

    def provider_states(self) -> list[dict]:
        """Structured per-provider status for the app API."""
        now = time.time()
        out = []
        for p in self.cfg.providers:
            if not p.enabled and not p.catalog:
                state = "disabled"
            elif self._down_until.get(p.name, 0) > now:
                state = "cooldown"
            elif not p.api_key() and not p.keyless:
                state = "no_key"
            else:
                state = "ready"
            out.append({"name": p.name, "model": p.model, "state": state,
                        "light": p.light, "catalog": p.catalog,
                        # selectable for sub-agents / auxiliary jobs: has a
                        # key (or needs none), even when off in the chain
                        "worker_ok": bool(p.api_key() or p.keyless),
                        "key_env": p.api_key_env,
                        "pinned": p.name == self._pin,
                        "served_last": p.name == self.last_served})
        return out

    def light_ready(self) -> bool:
        """Whether a light call can be made at all right now (row 17).

        The post-turn review asks this BEFORE it calls: a cooling free model
        costs zero calls rather than one failed call, and the answer is the
        same question the chain itself asks. Never raises - a chain that
        cannot say is a chain that cannot serve."""
        try:
            return bool(self._available(light=True))
        except Exception:                          # noqa: BLE001
            return False

    def _available(self, light: bool = False,
                   background: bool = False) -> list[Provider]:
        out = self._available_inner(light, True, background)
        if not out and (self._pin is not None
                        or WORKER_PREF.get() is not None):
            # the pinned entry (or the preferred entry restricting an
            # aux/sub-agent call) is cooling, keyless or benched: fall
            # through to the enabled chain instead of failing the call
            out = self._available_inner(light, False, background)
            self.pin_fell_back = bool(out)
        else:
            self.pin_fell_back = False
        return out

    def _window_note(self, event: str, **fields) -> None:
        """Say a chain choice once, not every turn.

        A record repeated every turn is a record nobody reads. The note is
        emitted when the choice or the shortfall changes, which is exactly
        when someone needs to know."""
        key = (event,) + tuple(sorted((k, str(v)) for k, v in fields.items()))
        if getattr(self, "_window_note_last", None) == key:
            return
        self._window_note_last = key
        cb = getattr(self, "on_event", None)
        if cb:
            try:
                cb(event, **fields)
            except Exception:
                pass

    def window_shortfall(self, need: int) -> tuple:
        """(name, window) of the entry a turn would use when the floor is
        bigger than anything in the chain. ("", 0) when nothing is short.

        Asked at refusal time rather than remembered from the last pick: the
        refusal is raised while the message is being built, before the chain
        is consulted, so a note from the previous turn would name the previous
        turn's entry. The pin and the cooldown ladder are honoured, because
        the point is to name the model he would actually get."""
        try:
            need = int(need or 0)
        except (TypeError, ValueError):
            return ("", 0)
        if need <= 0:
            return ("", 0)
        try:
            provs = self._available()
        except Exception:
            return ("", 0)
        declared = [p for p in (provs or [])
                    if int(getattr(p, "context", 0) or 0)]
        if not declared:
            return ("", 0)
        big = max(declared, key=lambda p: int(getattr(p, "context", 0) or 0))
        have = int(getattr(big, "context", 0) or 0)
        if have >= need:
            return ("", 0)
        return (big.name, have)

    def _window_filter(self, providers: list) -> list:
        """A provider whose window cannot hold the floor is not a candidate.

        THE FLOOR IS NOT NEGOTIABLE (main 12-17). The typed rules are
        behaviour and the tool schemas are the tools, so a route too small for
        them is not a route. Picking it and refusing every turn is worse than
        not offering it, and refusing without saying which entry was too small
        blames the message for the chain's problem.

        Three cases, and the awkward ones are deliberate:
        - a context of 0 is UNKNOWN, not small: kept, because dropping every
          entry that does not declare a window would break the ones that work
          today;
        - a pinned entry under the floor is kept and named. The pin is his
          choice, so the turn does not quietly go to another model; the record
          says the pin is the problem and the refusal sentence can say it too;
        - every entry under the floor: the largest is used and the shortfall
          is recorded, because a chain that cannot hold the floor should still
          say what it is short of rather than fail with no number."""
        need = int(self.__dict__.get("min_context", 0) or 0)
        if need <= 0 or not providers:
            return providers
        big = max(providers, key=lambda p: int(getattr(p, "context", 0) or 0))
        keep, small = [], []
        for p in providers:
            c = int(getattr(p, "context", 0) or 0)
            (small if (c and c < need) else keep).append(p)
        if not small:
            return providers
        if self._pin is not None and any(p.name == self._pin for p in small):
            c = int(getattr(big, "context", 0) or 0)
            self._window_note("chain_pin_under_floor", pinned=self._pin,
                              need=need, short=need - c)
            return providers
        if keep:
            self._window_note("chain_skipped_under_floor",
                              chosen=keep[0].name,
                              skipped=",".join(p.name for p in small),
                              need=need)
            return keep
        self._window_note("chain_all_under_floor", chosen=big.name,
                          need=need,
                          short=need - int(getattr(big, "context", 0) or 0),
                          skipped=",".join(p.name for p in small
                                           if p.name != big.name))
        return [big]

    @staticmethod
    def _same_slot_pair(a: Provider, b: Provider) -> bool:
        """Two entries that serve the same model on the same endpoint.

        NEVER RACE THESE (12-15): the answers are identical, so the race can
        only buy first-byte latency, and it spends the loser's quota for
        nothing - measured live, the front hedged two interchangeable NIM
        keys on every turn, so every turn cost two calls where one would do.
        A race is worth having only between genuinely different models or
        providers.
        """
        return (a.model or "") == (b.model or "") and \
            (a.base_url or "") == (b.base_url or "")

    def _same_slot(self, p: Provider) -> bool:
        """Is this entry the same model on the same endpoint as the pinned
        one? The NIM keys are interchangeable accounts under one model, so a
        pin on one of them must not strand the other two. Matching is on
        model and base_url ONLY - never on a key or account name - so a
        genuinely different model or endpoint is never swapped in, and a
        pinned chat still runs exactly one model.
        """
        pin = next((x for x in self.cfg.providers
                    if x.name == self._pin), None)
        if pin is None:
            return False
        return (p.model or "") == (pin.model or "") and \
            (p.base_url or "") == (pin.base_url or "")

    def _available_inner(self, light: bool, honor_pin: bool,
                         background: bool = False) -> list[Provider]:
        now = time.time()
        out = []
        pref = WORKER_PREF.get()
        for p in self.cfg.providers:
            # a sub-agent's own provider is reachable even when the main
            # chat is pinned to another entry
            if honor_pin and self._pin is not None \
                    and p.name not in (self._pin, pref) \
                    and not self._same_slot(p):
                continue
            # an entry the owner picked for sub-agents or an auxiliary job
            # runs even when it is off in the failover chain (needs a key)
            if not p.enabled and not (
                    p.name == pref or (
                        honor_pin and p.catalog and p.name == self._pin)):
                continue
            if not honor_pin and p.name == self._pin and p.catalog:
                continue
            # A COOLING KEY IS NOT A CANDIDATE (row 89): this is what makes a
            # 429 on one interchangeable key move the turn to the next one
            # and keep it there while the first cools.
            if self._down_until.get(p.name, 0) > now:  # cooling: skip key
                continue
            if self._setaside.get(p.name, 0) > now:
                continue
            if self.__dict__.get("_parked", {}).get(p.name):
                # parked: a rejected key or one that spent the whole ladder
                # repeatedly is not a candidate at all, and the report names
                # it (keys.py)
                continue
            if background and self.__dict__.get("_bg_down_until", {}) \
                    .get(p.name, 0) > now:
                # benched for background work only (see _bg_fail)
                continue
            if not p.api_key() and not p.keyless:
                continue
            out.append(p)
        if light and any(p.light for p in out):
            # A LIGHT CHOICE IS ABOUT THE MODEL, NOT THE ACCOUNT (12-15):
            # one entry being marked light put it ahead of its own
            # interchangeable siblings on every casual turn, so a four-key
            # pool served 4/3/1/0 with the first key never reached. An
            # entry whose slot is light is light too.
            _lit = [q for q in out if q.light]

            def _is_light(p, _lit=_lit):
                return p.light or any(self._same_slot_pair(p, q)
                                      for q in _lit)
            out.sort(key=lambda p: not _is_light(p))
            # casual chat: try light-flagged providers first, keep the rest
            # as fallback (idea: picoclaw's rule-based model routing).
            # With no light provider enabled, every enabled provider is a
            # candidate (stable order), so light calls never fail on that.
            out.sort(key=lambda p: not p.light)
        if pref:
            out.sort(key=lambda p: p.name != pref)   # stable: rest keep order
            if self._pin is not None and honor_pin:
                out = [p for p in out if p.name == pref] + [
                    p for p in out if p.name == self._pin and p.name != pref]
        elif self.__dict__.get("_fb_items") and (
                self._pin is None or not honor_pin):
            # the owner's list: each item is an entry with its own model id;
            # an entry may repeat with different models
            by = {p.name: p for p in out}
            seq = [dataclasses.replace(by[i["provider"]], model=i["model_id"])
                   if i.get("model_id") else by[i["provider"]]
                   for i in self._fb_items if i["provider"] in by]
            seen = {i["provider"] for i in self._fb_items}
            out = seq + [p for p in out if p.name not in seen]
        return out

    @staticmethod
    def _model_of(p: Provider) -> str:
        """The model id to call: a sub-agent's own id on its own entry,
        else the entry's model."""
        mid = WORKER_MODEL.get()
        return mid if mid and p.name == WORKER_PREF.get() else p.model

    def apply_model_config(self, mc: dict) -> None:
        """Owner's model settings over the yaml: context overrides, the
        fallback list (listed models are on, in that order; the rest are
        off) and which models are auxiliary (light). Keys left out keep
        the yaml value."""
        base = self.__dict__.setdefault("_mc_base", {
            "order": [p.name for p in self.cfg.providers],
            "ctx": {p.name: p.context for p in self.cfg.providers},
            "light": {p.name: p.light for p in self.cfg.providers},
            "enabled": {p.name: p.enabled for p in self.cfg.providers}})
        self._fb_items = mc.get("fallback_items") or []
        self._aux = {k: v for k, v in (mc.get("aux") or {}).items()
                     if isinstance(v, dict) and v.get("provider")}
        by = {p.name: p for p in self.cfg.providers}
        base.setdefault("model", {p.name: p.model for p in self.cfg.providers})
        for n, p in by.items():
            p.model = (mc.get("models") or {}).get(n) or base["model"].get(n, p.model)
            v = (mc.get("context") or {}).get(n)
            p.context = int(v) if v else base["ctx"].get(n, 0)
            if "auxiliary" in mc and mc["auxiliary"] is not None:
                p.light = n in mc["auxiliary"]
            else:
                p.light = base["light"].get(n, p.light)
            if p.catalog:
                p.enabled = n in (mc.get("fallback") or [])
            elif mc.get("fallback") is not None:
                p.enabled = n in mc["fallback"] or n == self._pin
            else:
                p.enabled = base["enabled"].get(n, True)
        order = mc.get("fallback") or base["order"]
        rank = {n: i for i, n in enumerate(order)}
        self.cfg.providers.sort(key=lambda p: (
            rank.get(p.name, 10_000), base["order"].index(p.name)
            if p.name in base["order"] else 0))

    def status_lines(self) -> list[str]:
        now = time.time()
        lines = []
        if self.last_served:
            lines.append(f"last reply served by: {self.last_served}")
        for p in self.cfg.providers:
            if not p.enabled:
                lines.append(f"{p.name}: disabled in config")
                continue
            d = self._down_until.get(p.name, 0)
            if d > now:
                lines.append(f"{p.name}: cooldown {d - now:.0f}s")
            elif not p.api_key():
                lines.append(f"{p.name}: no key ({p.api_key_env})")
            else:
                lines.append(f"{p.name}: ready ({p.model})")
        return lines

    async def _call_timed(self, p: Provider, send: list,
                          tools: list | None, max_tokens: int | None,
                          on_delta=None,
                          fb: asyncio.Event | None = None) -> dict:
        """One provider call under two clocks (benchmark 2): the whole-call
        cap (p.timeout + grace) and a first-byte deadline
        (p.first_byte_timeout) that cancels a call whose server never
        starts answering, independent of how long a healthy stream may
        run."""
        fb = fb or asyncio.Event()
        fired = {"fb": False}
        gate = (self._inflight.setdefault(
            p.name, asyncio.Semaphore(p.max_inflight))
            if p.max_inflight else contextlib.nullcontext())
        await self._pace(p)

        activity = [time.monotonic()]

        async def _fb_watch(call_task):
            try:
                await asyncio.wait_for(fb.wait(), p.first_byte_timeout)
            except asyncio.TimeoutError:
                fired["fb"] = True
                call_task.cancel()
                return
            except asyncio.CancelledError:
                return                  # the call answered; stand down
            # a drip-feed that goes quiet mid-stream held turns for the
            # whole 60-240s call cap (dogfood 12-09): after first byte a
            # chunk-idle stream is as dead as a server that never started
            idle_cap = max(float(p.first_byte_timeout), 10.0)
            try:
                while not call_task.done():
                    await asyncio.sleep(2.0)
                    if time.monotonic() - activity[0] > idle_cap:
                        fired["fb"] = True
                        call_task.cancel()
                        return
            except asyncio.CancelledError:
                pass

        async with self._sem, gate:
            call_task = asyncio.create_task(self._call(
                p, send, tools, max_tokens, on_delta=on_delta,
                first_byte=fb, activity=activity,
                # the cap and the lane come from the context this call runs
                # in: _call_timed is only reached on the front lane
                no_content_cap=float(getattr(
                    self.cfg, "no_content_cap", 28.0) or 0),
                light=bool(LIGHT_TURN.get()), background=False))
            wd = asyncio.create_task(_fb_watch(call_task))
            try:
                return await asyncio.wait_for(
                    call_task, timeout=p.timeout + _CALL_GRACE)
            except asyncio.CancelledError:
                if fired["fb"]:
                    # the first-byte watchdog's cancel reads as a
                    # CancelledError out of wait_for: re-raise it as the
                    # timeout it is, so the chain's failover handling
                    # treats it like any other dead server
                    raise asyncio.TimeoutError(
                        f"{p.name}: no first byte in "
                        f"{p.first_byte_timeout}s")
                raise
            finally:
                wd.cancel()

    def _succeed(self, p: Provider, out: dict, send: list) -> dict:
        """The success accounting every winning call gets."""
        self._record_usage(p, out, send)
        self._empties_seen = 0
        _cleared = self._fails.pop(p.name, None) is not None
        self.__dict__.get("_bg_fails", {}).pop(p.name, None)
        if _cleared:
            self._save_cleared_streak()
        self._learn_ok(p)
        self.last_served = p.name
        self.last_account = p.account or p.api_key_env
        self.last_usage = _usage_of(out, p)
        self.last_reasoning = out.get("reasoning") or ""
        self.last_reasoning_ms = int(out.get("reasoning_ms") or 0)
        return out

    async def _hedged(self, p1: Provider, p2: Provider, messages: list,
                      tools: list | None, max_tokens: int | None,
                      on_delta=None):
        """Benchmark 2: hedge a front call across the first two healthy
        providers. The first starts alone; the second joins only after
        hedge_delay_s of silence from the first (or its early failure), so
        a fast first provider never spends the second one's quota. The
        first VALID first byte wins, the loser is cancelled. Deltas buffer
        until the winner is known, so the app stream never doubles.
        Returns (out, winner) or None when neither answered in time (the
        starters cool down; the caller walks on). When the race picked a
        winner that then failed (died mid-stream or answered empty), the
        loser is innocent - _hedge_failed names the winner so the caller
        skips only it instead of both."""
        state = {"winner": None}
        self._hedge_failed = None
        bufs: dict[str, list] = {}

        def mk(p):
            def d(piece):
                w = state["winner"]
                if w is None:
                    bufs[p.name].append(piece)
                elif w == p.name and on_delta:
                    try:
                        on_delta(piece)
                    except Exception:
                        pass
            return d

        delay = float(self._pcfg("hedge_delay_s", 5.0))
        fbs: dict[str, asyncio.Event] = {}
        tasks: dict[str, asyncio.Task] = {}
        sends: dict[str, list] = {}

        def start(p):
            win = p.context or DEFAULT_CONTEXT
            send = _with_flush_note(messages, win)
            if win:
                send, _ = _fit_messages(send, tools,
                                        max_tokens or p.max_tokens, win)
            sends[p.name] = send
            bufs[p.name] = []
            fbs[p.name] = asyncio.Event()
            tasks[p.name] = asyncio.create_task(self._call_timed(
                p, send, tools, max_tokens, mk(p), fbs[p.name]))

        start(p1)
        t0 = time.monotonic()
        deadline = t0 + delay + max(p1.first_byte_timeout,
                                    p2.first_byte_timeout) + 2
        while state["winner"] is None:
            if p2.name not in tasks:
                t1 = tasks[p1.name]
                failed = t1.done() and (t1.cancelled()
                                        or t1.exception() is not None)
                if failed or time.monotonic() - t0 >= delay:
                    start(p2)          # silent past the delay: hedge joins
                elif fbs[p1.name].is_set() or t1.done():
                    state["winner"] = p1.name   # answered inside the delay
                    break
            else:
                for name, ev in fbs.items():
                    if ev.is_set() and not tasks[name].done():
                        state["winner"] = name
                        break
                if state["winner"] is None:
                    # a call that FINISHED before the poll also had bytes
                    done_ok = [n for n, t in tasks.items()
                               if t.done() and not t.cancelled()
                               and t.exception() is None]
                    if done_ok:
                        state["winner"] = done_ok[0]
                if all(t.done() for t in tasks.values()):
                    break
            if state["winner"] or time.monotonic() > deadline:
                break
            await asyncio.sleep(0.02)
        w = state["winner"]
        if w is None:
            for t in tasks.values():
                t.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            for p in (p1, p2):
                if p.name not in tasks:
                    continue           # never started: no fault, no cooldown
                t = tasks[p.name]
                if t.cancelled() or not t.done() \
                        or t.exception() is not None:
                    self._fail(p, "5xx")
                    self._down_reason[p.name] = "no first byte in time"
            return None
        losers = [n for n in tasks if n != w]
        # A RACE LOSER LEAVES NO RECORD (12-15): the front hedges its first
        # two healthy providers and cancels the loser, so a key can lose
        # every single race and look idle rather than broken - measured
        # live, key 1 was tried first on every turn, never served, and
        # nothing anywhere said why. Say who won and who was cancelled.
        if getattr(self, "on_event", None):
            try:
                self.on_event("hedge_result", winner=w, losers=losers)
            except Exception:
                pass
        for n in losers:
            tasks[n].cancel()
        await asyncio.gather(*(tasks[n] for n in losers),
                             return_exceptions=True)
        if on_delta:
            for piece in bufs[w]:
                try:
                    on_delta(piece)
                except Exception:
                    pass
        bufs[w].clear()
        try:
            out = await tasks[w]
        except Exception:
            self._hedge_failed = w
            return None            # winner died mid-stream: walk the chain
        if not (out.get("content") or "").strip() \
                and not out.get("tool_calls"):
            self._hedge_failed = w
            return None
        winner = p1 if w == p1.name else p2
        return self._succeed(winner, out, sends[w]), winner.name

    async def chat(self, messages: list, tools: list | None = None,
                   max_tokens: int | None = None,
                   needs_vision: bool = False,
                   light: bool = False,
                   background: bool = False,
                   task: str | None = None,
                   hedge: bool = False,
                   pin_head: bool = False,
                   _on_delta=None) -> dict:
        """task names an auxiliary job (title, compression, memory,
        heartbeat, watch, steering): when the owner set a provider and
        model id for it, that entry is tried first with that model id,
        the rest of the chain follows."""
        aux = (self.__dict__.get("_aux") or {}).get(task) if task else None
        # a stream that reasons past this without a word or a tool call is
        # abandoned so the chain can try another key inside the same turn
        _ncc = float(getattr(self.cfg, "no_content_cap", 28.0) or 0)
        tok = LIGHT_TURN.set(light)
        try:
            if aux and WORKER_PREF.get() is None:
                t1, t2 = WORKER_PREF.set(aux["provider"]), WORKER_MODEL.set(
                    aux.get("model_id") or None)
                try:
                    return await self._chat(messages, tools, max_tokens,
                                            needs_vision, light, background,
                                            _on_delta, hedge=hedge,
                                            pin_head=pin_head)
                finally:
                    WORKER_PREF.reset(t1); WORKER_MODEL.reset(t2)
            return await self._chat(messages, tools, max_tokens,
                                    needs_vision, light, background,
                                    _on_delta, hedge=hedge,
                                    pin_head=pin_head)
        finally:
            LIGHT_TURN.reset(tok)

    async def _chat(self, messages: list, tools: list | None = None,
                    max_tokens: int | None = None,
                    needs_vision: bool = False,
                    light: bool = False,
                    background: bool = False,
                    _on_delta=None,
                    hedge: bool = False,
                    pin_head: bool = False) -> dict:
        # a stream that reasons past this without a word or a tool call is
        # abandoned so the chain can try another key inside the same turn
        _ncc = float(getattr(self.cfg, "no_content_cap", 28.0) or 0)
        """Return the assistant message dict {content, tool_calls?}. Raises
        AllProvidersDown when every provider is cooling off or failing.
        A reasoning model can spend a small cap on thinking and return an
        empty completion, so a capped call is raised to a floor that
        covers reasoning. background=True is for quiet jobs (heartbeat,
        auto-remember, summaries): one capped attempt per provider and
        failures never touch the cooldown ladder, so a background job can
        never wedge the front chat."""
        if self.usage_store is not None:
            from . import usage as _usage
            _tid, _owner = _usage.CTX.get()
            if _usage.paused_for(self.usage_store, _owner and not background):
                raise BudgetPaused()
        if max_tokens is not None and max_tokens < _REASONING_FLOOR:
            max_tokens = _REASONING_FLOOR
        cap0 = max_tokens          # each provider starts at this cap
        for _round in (0, 1):
            providers = self._available(light=light, background=background)
            # before the hedge, before the cooldown ladder: an entry that
            # cannot hold the floor is not a candidate to race
            providers = self._window_filter(providers)
            # THE FILTER BELOW IS THE ONLY PLACE THAT ASKS ABOUT VISION
            # (main 12-16): the diagnostic further down used to call
            # _sees_images itself, which made a second door onto the same
            # question and an undeclared one. The names it dropped are handed
            # over instead.
            _blind = set()
            if needs_vision:
                _before = [p.name for p in providers]
                providers = [p for p in providers if self._sees_images(p)]
                _blind = set(_before) - {p.name for p in providers}
                # PROVEN EYES FIRST: an entry the probe watched name the
                # colour of a red square goes ahead of one that merely claims
                # image input, so a photo is not spent on a maybe. Stable, so
                # the configured order still decides among equals.
                _eyes = self.__dict__.get("_eyes") or {}
                providers = sorted(providers,
                                   key=lambda _p: 0 if _eyes.get(_p.name)
                                   else 1)
                if not providers and not self._vision_possible():
                    # nothing usable can see: the cooldown path below would
                    # blame a rate limit and park a turn that no wait can
                    # fix. Say the real reason (see NoVisionProvider).
                    raise NoVisionProvider()
            providers = [p for p in providers if self._within_budget(p)]
            if providers and not background and len(providers) > 1:
                # SPREAD THE POOL (12-15): the chain used to start at its
                # head every time, so the first key did all the work, ran
                # dry first, and every 429 cost a round trip before the
                # call landed on a key with room. Order the candidates by
                # the headroom each one's own bucket has left; the sort is
                # stable, so ties keep the configured order and a
                # single-key install is unchanged.
                providers = sorted(providers,
                                   key=lambda _p: self._headroom(_p, background),
                                   reverse=True)
            if providers:
                break
            wait = min(
                (max(self._down_until.get(p.name, 0) - time.time(), 5)
                 for p in self.cfg.providers),
                default=30,
            )
            reasons = self._blocked_reasons(
                light=light, background=background, blind=_blind)
            cb = getattr(self, "on_event", None)
            if cb:
                try:
                    cb("all_providers_cooling", wait=round(wait),
                       reasons=reasons)
                except Exception:
                    pass
            if _round == 0 and wait <= 25:
                # the shortest cooldown is short: wait it out, not fail
                await asyncio.sleep(finite_wait(wait))
                continue
            soonest = min(
                self.cfg.providers,
                key=lambda p: self._down_until.get(p.name, 0),
                default=None)
            raise AllProvidersDown(
                wait,
                provider=soonest.name if soonest else "",
                model=soonest.model if soonest else "",
                reason=self.pool_line(),
                kind=self.cooling_kind())

        # V token-bucket pacing: providers with a token ready go first;
        # when every bucket is empty, wait for the soonest refill instead
        # of reporting "unavailable". A full bucket (after ~60s idle)
        # allows a burst of up to rpm calls.
        def _gap(p):
            return self._bucket_wait(p, background)
        free = [p for p in providers if _gap(p) <= 0]
        if not free:
            soonest = min(providers, key=_gap)
            await asyncio.sleep(finite_wait(_gap(soonest)))
            free = [soonest]
        if len(free) > 1 and not background \
                and self._same_slot_pair(free[0], free[1]):
            # STRICT ROUND-ROBIN OVER THE HEALTHY KEYS (12-15): ordering by
            # headroom alone ping-pongs between two keys, because the one
            # just used is the only one below full. Rotating the head each
            # turn spreads the pool evenly; headroom still decides who is
            # eligible, so a cooling or paced key is never forced in.
            _grp = [p for p in free
                    if self._same_slot_pair(p, free[0])]
            self._rr = (getattr(self, "_rr", 0) + 1) % len(_grp)
            _k = self._rr
            _grp = _grp[_k:] + _grp[:_k]
            free = _grp + [p for p in free if p not in _grp]
        providers = free + [p for p in providers if p not in free]

        if hedge and not background and len(providers) >= 2 \
                and providers[0].light == providers[1].light \
                and not self._same_slot_pair(providers[0], providers[1]):
            # benchmark 2: the front races its first two healthy
            # providers of the SAME tier (a light fallback never steals a
            # complex turn); the first valid first byte serves the turn
            res = await self._hedged(providers[0], providers[1],
                                     messages, tools, cap0, _on_delta)
            if res is not None:
                return res[0]
            failed = getattr(self, "_hedge_failed", None)
            if failed:
                # the race's winner failed alone (empty answer, died
                # mid-stream): the cancelled loser stays in the chain
                providers = [p for p in providers if p.name != failed]
            else:
                providers = providers[2:]
            if not providers:
                if needs_vision:
                    # the raced pair both failed and nothing that can see is
                    # left: say it, do not park on a cooldown
                    raise VisionUnavailable()
                soonest = min(
                    self.cfg.providers,
                    key=lambda p: self._down_until.get(p.name, 0),
                    default=None)
                wait = max(
                    (self._down_until.get(soonest.name, 0)
                     - time.time()), 5) if soonest else 30
                raise AllProvidersDown(
                    wait, provider=soonest.name if soonest else "",
                    model=soonest.model if soonest else "",
                    reason=self.pool_line(),
                    kind=self.cooling_kind())

        last_err: Exception | None = None
        _busy = False        # a 429/5xx on the image path is a wait, not a
                             # verdict about the image
        _VISION_CALL.set(bool(needs_vision))
        for p in providers:
            if not p.api_key() and not p.keyless:
                # NOT CONFIGURED IS NOT A FAILURE: an entry with no key is
                # skipped before it is called, so it takes no capacity and
                # never earns a cooldown for a request it could not make.
                # The app shows it as "no key" until one is saved.
                self._down_reason[p.name] = f"no key ({p.api_key_env})"
                continue
            boosted = False
            max_tokens = cap0
            for attempt in ((0,) if background else (0, 1)):
                t_call = time.monotonic()
                try:
                    gate = (self._inflight.setdefault(
                        p.name, asyncio.Semaphore(p.max_inflight))
                        if p.max_inflight else contextlib.nullcontext())
                    win = p.context or DEFAULT_CONTEXT
                    send = _with_flush_note(messages, win)
                    if win:
                        send, dropped = _fit_messages(
                            send, tools, max_tokens or p.max_tokens,
                            win, pin_head=pin_head)
                        if dropped:
                            cb = getattr(self, "on_event", None)
                            if cb:
                                try:
                                    cb("context_trim", provider=p.name,
                                       dropped_turns=dropped)
                                except Exception:
                                    pass
                    await self._pace(p, background)
                    async with self._sem, gate:
                        # one wall-clock cap per provider call: a
                        # drip-feeding stream resets httpx's read
                        # timeout on every chunk and can hang a turn
                        # forever (dogfood 12-08: 15 min, no watchdog)
                        if hedge and not background:
                            # front calls also carry a first-byte
                            # deadline (benchmark 2)
                            out = await self._call_timed(
                                p, send, tools, max_tokens,
                                on_delta=_on_delta)
                        else:
                            out = await asyncio.wait_for(
                                self._call(p, send, tools, max_tokens,
                                           on_delta=_on_delta,
                                           no_content_cap=float(getattr(
                                               self.cfg, "no_content_cap",
                                               28.0) or 0),
                                           light=light,
                                           background=background),
                                timeout=p.timeout + _CALL_GRACE)
                    self._record_usage(p, out, send)
                    self._empties_seen = 0
                    _cleared = (self._fails.pop(p.name, None) is not None) \
                        | (self._setaside.pop(p.name, None) is not None)
                    self._key_429s.pop(p.name, None)
                    self._setaside_reason.pop(p.name, None)
                    if _cleared:
                        self._save_cleared_streak()
                    self.__dict__.get("_bg_fails", {}).pop(p.name, None)
                    self._learn_ok(p)
                    self.last_served = p.name
                    self.last_account = p.account or p.api_key_env
                    self.last_usage = _usage_of(out, p)
                    self.last_reasoning = out.get("reasoning") or ""
                    self.last_reasoning_ms = int(out.get("reasoning_ms") or 0)
                    return out
                except _RateLimited as rl:
                    self._learn_429(p)
                    self._count_429(p, getattr(rl, "retry_after", 0) or 0)
                    if background:
                        # a quiet job never cools a provider the front
                        # chat needs, but a dead entry is benched for
                        # background work or it absorbs every quiet call
                        self._bg_fail(p)
                        last_err = rl
                        break
                    ra = getattr(rl, "retry_after", 0)
                    # pinned by tests/test_llm_stream.py::
                    # test_stream_failover_after_429 (pool: straight to the
                    # next key) and ::test_a_lone_provider_takes_its_bounded_
                    # 429_retry (alone: retry in place). Do not "fix" one
                    # without the other.
                    # A transient 429 gets one bounded same-model retry
                    # (2-5s) before cooling down and advancing, and only
                    # when there is no other key to try: in a pool the next
                    # key answers faster than a 2-5s retry, so the 429 goes
                    # straight to cooldown.
                    #
                    # A SIMPLE-TIER TURN WAITS IT OUT TOO WHEN IT IS ALONE
                    # (main 12-16): the light rule rests on "the next
                    # provider answers faster than the retry window" (live
                    # 12-09: zai overload 429s on the light lane cost a
                    # retry plus a second 429 every turn), and with one
                    # entry there is no next provider. A light turn used to
                    # park on the all-cooling wait and come back through the
                    # front's own retry with nothing said, so he sat through
                    # it in silence. The wait now says so when it runs past
                    # a couple of seconds, once for the wait.
                    if attempt == 0 and ra <= 5 and len(providers) == 1:
                        wait_s = 2 + random.random() * 3
                        if wait_s >= _WAIT_NOTE_AFTER:
                            cb = getattr(self, "on_wait", None)
                            if cb:
                                try:
                                    _r = cb(wait_s, p.name, p.model)
                                    if asyncio.iscoroutine(_r):
                                        await _r
                                except Exception:
                                    pass
                        await asyncio.sleep(finite_wait(wait_s))
                        continue
                    wait = self._fail(p, "429", server_wait=ra)
                    # A DAY CAP IS NAMED AS ONE (12-17): this read only the
                    # Retry-After, so a provider that answered "free-models-
                    # per-day" with no header was reported as "429 for 60s" -
                    # a duration he can do nothing about instead of the cap
                    # that is the reason. The window classification the
                    # setaside uses is asked too, and so is what the provider
                    # actually said.
                    # THE REASON COMES FROM THE PRODUCER (gate 7, 12-17):
                    # this arm used to read the exception's text for a
                    # per-day slug, but _RateLimited carries only the
                    # provider's name, so it could never fire. What the
                    # provider said is classified where the body still
                    # exists - every 429 raise site parses it into
                    # retry_after - and this only has to read the number.
                    # THE CLASS IS CARRIED, NOT INFERRED FROM THE NUMBER
                    # (#392, 12-21): `ra >= 3600` read the class out of a
                    # duration, and _daily_cap_wait answers "seconds to the
                    # next UTC midnight", so the inference flipped for the
                    # last hour of every UTC day - a provider that said
                    # "free-models-per-day" in its own words came out as
                    # "429 for 1800s", benched half an hour, instead of being
                    # named the day cap it is. The flag is set where the body
                    # is parsed and read here, so 23:30Z and 00:01Z classify
                    # the same. The design follows openclaw/openclaw
                    # docs/concepts/retry.md at d1f06a1f (MIT): an exhausted
                    # usage window is classified from the provider's own
                    # words, and the wait is a consequence carried beside it.
                    _win, _kind = self._window_of(p, ra)
                    _daily = getattr(rl, "daily", False) or _kind == "daily"
                    self._down_reason[p.name] = (
                        "daily cap, back at UTC midnight" if _daily
                        else f"429 for {round(wait)}s")
                    # WHAT THE PROVIDER SAID, NOT ONLY THE NUMBER (gate 3,
                    # 12-17): the class carries the message now, so the
                    # sentence a reader gets is the provider's own words for
                    # all five classes rather than four.
                    _said = str(getattr(rl, "message", "") or "").strip()[:160]
                    if _said:
                        self._down_reason[p.name] += f": {_said}"
                    last_err = rl
                    break
                except _ContextTooLong:
                    # caller retries with trimmed history
                    raise
                except _BillingError as e:
                    if background:
                        self._bg_fail(p)
                        last_err = e
                        break
                    # quota/billing errors disable the provider for hours
                    wait = self._fail(p, "billing")
                    self._down_reason[p.name] = \
                        f"quota/billing, disabled {round(wait / 3600)}h"
                    last_err = e
                    break
                except _AuthError as e:
                    if background:
                        self._bg_fail(p)
                        last_err = e
                        break
                    # a rejected key never recovers on its own
                    wait = self._fail(p, "billing")
                    self._down_reason[p.name] = "bad API key, disabled"
                    last_err = e
                    break
                except (httpx.HTTPError, _ServerError,
                        asyncio.TimeoutError) as e:
                    if _gateway_entry(p, self.cfg) and isinstance(
                            e, (httpx.TransportError, OSError)):
                        # THE GATEWAY IS AN EXTENSION (12-16, the owner's
                        # rule): an enabled gateway that is not running must
                        # never fail a turn. Skip this entry with no cooldown
                        # and let the chain reach a provider that answers
                        # directly; the reason is said once, in the trace.
                        note = (f"key gateway at {p.base_url} is not "
                                f"running ({type(e).__name__}); using the "
                                f"providers directly")
                        first = not getattr(self, "gateway_absent", "")
                        self.gateway_absent = note
                        self._down_reason[p.name] = "gateway not running"
                        if first:
                            cb = getattr(self, "on_event", None)
                            if cb:
                                try:
                                    cb("gateway_absent", provider=p.name,
                                       url=p.base_url, reason=note)
                                except Exception:
                                    pass
                        last_err = e
                        break
                    if background:
                        self._bg_fail(p)
                        last_err = e
                        break
                    self._down_reason[p.name] = _req_note(messages, e)
                    if attempt == 0 and time.monotonic() - t_call < 20:
                        # transient blip: one bounded same-model retry
                        # (2-5s) before burning a cooldown. A call that
                        # already burned long seconds (a hang cut by the
                        # wall-clock cap) is no blip: the next provider
                        # is more likely healthy than this model is in
                        # its next 90s (live dogfood 12-09: a hung z.ai
                        # attempt retried in place doubled a front stall
                        # to a 247s answer)
                        await asyncio.sleep(2 + random.random() * 3)
                        continue
                    wait = self._fail(p, "5xx")
                    self._down_reason[p.name] = \
                        f"error {type(e).__name__}"
                    last_err = e
                    break
                except _NoContent as e:
                    # a healthy connection with nothing coming out of it: the
                    # model is reasoning, not answering (live 12-15: 782 and
                    # 1616 reasoning chunks, zero content, over 60s). Record
                    # why, then try another key rather than waiting out the
                    # turn; two of these in one call end it with an honest
                    # empty so the agent can say so in one sentence.
                    if background:
                        self._bg_fail(p)
                        last_err = e
                        break
                    self._down_reason[p.name] = (
                        f"no answer in {round(e.waited)}s "
                        f"({e.chunks} reasoning chunks)")
                    cb = getattr(self, "trace_cb", None)
                    if cb:
                        try:
                            cb("no_content_cut", provider=p.name,
                               waited=round(e.waited, 1), chunks=e.chunks)
                        except Exception:
                            pass
                    self._nocontent_seen = getattr(
                        self, "_nocontent_seen", 0) + 1
                    last_err = e
                    if self._nocontent_seen >= 2:
                        self._nocontent_seen = 0
                        return {"content": "", "tool_calls": [],
                                "truncated": False, "usage": {},
                                "empty": True, "no_content": True}
                    continue
                except _EmptyCompletion as e:
                    # an empty completion from a capped call is the model
                    # spending the cap on reasoning, not a sick provider:
                    # it never escalates the ladder or dents health
                    if not boosted:
                        boosted = True
                        max_tokens = min((max_tokens or p.max_tokens) * 2,
                                         8192)
                        continue        # one retry with room to answer
                    last_err = e
                    # AN EMPTY IS NOT A SUCCESS AND NOT A SILENT SKIP
                    # (12-15): it used to advance to the next provider with
                    # no record at all, so one key could answer nothing on
                    # every single turn and nothing showed it - measured
                    # live, key 1 was tried first on nine turns, never
                    # served, and left no trace. Record it with its reason
                    # and let the ladder cool it briefly.
                    # RECORDED, NOT BENCHED (12-15): an empty is the model's
                    # behaviour, not a sick provider, so it leaves a trace and
                    # a reason but never touches the health ladder. A key that
                    # answers nothing on every turn still shows up in the
                    # trace and the rollup; a cooldown here would dent a
                    # healthy key and, with one provider, strand the turn.
                    cb = getattr(self, "trace_cb", None)
                    if cb:
                        try:
                            cb("provider_error", provider=p.name,
                               kind="empty")
                        except Exception:
                            pass
                    self._down_reason[p.name] = (
                        "empty answer (reasoning only)"
                        if (getattr(e, "reasoning", "") or "")
                        else "empty answer")
                    wait = 0.0
                    # two empties in a row (idea: hermes agent/
                    # empty_response_guard.py, MIT): the next model will
                    # most likely do the same, so stop walking the chain
                    self._empties_seen = getattr(self, "_empties_seen", 0) + 1
                    if self._empties_seen >= 2:
                        # AN EMPTY ANSWER IS A FAILED ANSWER, NOT A RESULT
                        # (main 12-17). This used to return
                        # {"content": "", "empty": True} - a success shape
                        # carrying a key no caller in the tree reads - so a
                        # turn whose model spent its whole budget in
                        # reasoning_content was handed an empty reply and
                        # said nothing at all. Measured with a real body
                        # (nvidia nemotron vl, finish_reason "length",
                        # content null, 700/700 completion tokens in
                        # reasoning): the streamed path returned that empty
                        # success while the same body non-streamed raised.
                        # Ending the ladder here reports it the way every
                        # other failure is reported, with the reason already
                        # recorded above.
                        self._empties_seen = 0
                        break
                    break
                except _RequestError as e:
                    # permanent: the provider is fine, the request is not.
                    # No same-model retry, no cooldown ladder - advance at
                    # once, and keep the server's own words for the owner.
                    # A PERMANENT REJECTION CONTRIBUTES NO WAIT (12-16). The
                    # retired-model branch used to bench the entry 86400s,
                    # and that bench was then reported to him as a rate
                    # limit with a duration - 1440 minutes is the 24-hour
                    # bench wearing the wrong name. Nothing is benched and
                    # nothing is waited out: the reason is kept for the
                    # owner and the turn says the request was rejected.
                    if e.status == 404 and _RETIRED_MARK.search(e.body):
                        # a genuinely retired/removed model is permanent, so
                        # the bench stays: it saves a doomed call on every
                        # turn. The bench is a cooldown and never a wait he
                        # is told about - the turn reports the rejection
                        # with no duration, because nothing frees up.
                        self._down_until[p.name] = time.time() + 86400
                        self._down_reason[p.name] = "model retired/removed"
                    else:
                        # any other permanent 4xx - a model name that does
                        # not exist, a malformed body: no bench at all
                        self._down_reason[p.name] = _req_note(messages, e)
                    last_err = e
                    break
                except _BadResponse as e:
                    if background:
                        self._bg_fail(p)
                        last_err = e
                        break
                    self._fail(p, "5xx")
                    self._down_reason[p.name] = _req_note(messages, e)
                    last_err = e

        soonest = min(self.cfg.providers,
                      key=lambda p: self._down_until.get(p.name, 0),
                      default=None)
        wait = max((self._down_until.get(soonest.name, 0) - time.time()),
                   5) if soonest else 30
        _lw = (self.__dict__.get("_last_wait") or {}).get(
            soonest.name if soonest else "", 0)
        if _lw and _lw > wait:
            # A LONE PROVIDER IS NEVER BENCHED, so its cooldown is empty and
            # the wait fell back to the 5s floor - a 45s Retry-After was
            # reported as five seconds, so the turn said nothing and the
            # park retried far too early (12-16). The wait the server
            # promised is the honest number to name.
            wait = _lw
        if needs_vision and last_err is not None and providers \
                and all(self._sees_images(p) for p in providers):
            # every provider that could have read the image failed at it. A
            # cooldown would park the turn on a wait that is not the reason,
            # and he would get silence (live 12-11, nim-vision 503).
            _vf = vision_failure(providers[0].name, last_err,
                                 sent_bytes=image_payload_bytes(messages))
            # EVERY provider's answer, not only the last one: the exception
            # the chain raises is the final provider's failure, so with one
            # 503 and then a 400 the informative one is invisible. The reason
            # table already holds each of them.
            _vf.attempts = {q.name: str(self._down_reason.get(q.name, ""))[:200]
                            for q in providers}
            raise _vf from last_err
        if last_err:
            # a request the provider refused outright is not a wait: there
            # is nothing to wait for, and any number here becomes a
            # sentence about a rate limit that never happened
            _perm = isinstance(last_err, _RequestError)
            # WHAT ACTUALLY HAPPENED, WHEN THE ANSWER WAS EMPTY (main 12-17):
            # a model that spent its whole budget in reasoning and answered
            # nothing is neither a rate limit nor a dead provider, and the
            # generic line said neither. The reason is recorded per provider
            # above; it is carried here so the sentence can say it.
            _why = ""
            if isinstance(last_err, _EmptyCompletion):
                _said = " ".join(str(v) for v in self._down_reason.values())
                _why = ("The model spent its whole budget thinking and never "
                        "answered." if "reasoning only" in _said else
                        "The model answered nothing.")
            raise AllProvidersDown(
                0.0 if _perm else wait,
                provider=soonest.name if soonest else "",
                model=soonest.model if soonest else "",
                reason=(_why or self.pool_line() or self.refused_line()
                        or (str(last_err)[:200]
                            if isinstance(last_err, _RequestError) else "")),
                permanent=_perm,
                kind=("empty" if isinstance(last_err, _EmptyCompletion)
                      else "rejected" if _perm
                      else "quota" if isinstance(last_err, _RateLimited)
                      else "unavailable")
                ) from last_err
        raise AllProvidersDown(
            wait, provider=soonest.name if soonest else "",
            model=soonest.model if soonest else "",
            reason=self.pool_line() or self.refused_line(),
            # WHAT ENDED THE CHAIN, for the sentence a parked turn leaves him
            # (12-19). A 429 is a quota that ends on a clock; a 5xx is a
            # provider that is failing. Both carry retry_after, so the wait
            # could never tell them apart, and the caller that words the park
            # line was reading it instead of this.
            kind=("empty" if isinstance(last_err, _EmptyCompletion)
                  else "quota" if isinstance(last_err, _RateLimited)
                  else "unavailable"))

    async def chat_stream(self, messages: list, tools: list | None = None,
                          max_tokens: int | None = None,
                          needs_vision: bool = False,
                          light: bool = False,
                          on_delta=None) -> dict:
        """chat() with provider streaming: on_delta(text) fires per content
        chunk as it arrives. Same failover, cooldowns and return shape as
        chat(); only the wire mode differs."""
        return await self.chat(messages, tools=tools, max_tokens=max_tokens,
                               needs_vision=needs_vision, light=light,
                               _on_delta=on_delta)

    def _vision_possible(self) -> bool:
        """Whether any usable entry can see images, ignoring cooldown.

        This is the line between "a model will free up" and "this setup has
        no eyes": cooldown is temporary, a missing or keyless vision entry
        is not."""
        for p in self.cfg.providers:
            if not p.enabled and not p.keyless:
                continue
            if not p.api_key() and not p.keyless:
                continue
            if self._sees_images(p):
                return True
        return False

    def _sees_images(self, p: Provider) -> bool:
        """Vision for photo routing: what the entry claims, minus an entry
        the probe proved blind.

        The claim half is _sees_images_config. The verdict half is the
        red-square probe (agent._probe_eyes): a provider whose gateway
        silently drops the image from the body answers 200 about nothing,
        and its description of a picture it never saw is worse than saying
        so. No verdict yet is not a verdict: the entry is asked as before."""
        if not self._sees_images_config(p):
            return False
        verdict = (self.__dict__.get("_eyes") or {}).get(p.name)
        return True if verdict is None else bool(verdict)

    def _sees_images_config(self, p: Provider) -> bool:
        """The config flag wins when set; otherwise the probed capability
        table (modelcaps, set by the agent) gets a say, so a model that
        gained image input after the config was written still serves
        photos. This is the claim, not the proof."""
        if p.vision:
            return True
        look = self.__dict__.get("_caps_lookup")
        if look is None:
            return False
        try:
            return look(p.model) is True
        except Exception:
            return False

    async def probe_vision(self, p: Provider, timeout: float = 30.0):
        """Can this entry actually see? True/False, or None when the answer
        says nothing about vision.

        One solid red square and a question about its colour: only a "red"
        in the reply proves the pixels arrived (lifted: smixs/iva-agent
        ADR-0012 - a gateway can drop the image and answer 200 from the text,
        so "the request went through" proves nothing). A refusal of the
        image itself (400/413/415/422) is a property of the path and is
        remembered; a network failure, a cooldown, a bad key, a 5xx or a
        reply that spent its cap on reasoning is not a verdict at all."""
        from . import vision as _v
        msgs = [{"role": "user", "content": [
            {"type": "text", "text": _v.PROBE_PROMPT},
            {"type": "image_url", "image_url": {
                "url": _v.RED_SQUARE_URL}},
        ]}]
        try:
            # 512, not 64: measured on nim-vision 12-16 - a thinking model
            # spends a 64-token cap on reasoning and answers nothing
            # (_EmptyCompletion), which would leave every photo turn without
            # a verdict and pay for the probe again every minute
            out = await asyncio.wait_for(
                self._call(p, msgs, None, 512, light=True), timeout=timeout)
        except _RequestError as e:
            status = getattr(e, "status", None)
            if status in (400, 413, 415, 422):
                return False
            return None
        except Exception:
            return None
        text = (out.get("content") or "")
        if re.search(_v.PROBE_RE, text, re.I):
            return True
        if out.get("truncated"):
            return None          # thinking burned the cap: no answer either way
        return False

    def _bg_fail(self, p: Provider) -> None:
        """Bench a provider for background work only: a dead entry a
        quiet job keeps meeting first must not absorb every background
        call, while the front chat's cooldown ladder stays untouched."""
        fails = self.__dict__.setdefault("_bg_fails", {})
        n = fails.get(p.name, 0) + 1
        fails[p.name] = n
        self.__dict__.setdefault("_bg_down_until", {})[p.name] = \
            time.time() + min(120 * n, 900)

    def _spend_vision(self, needs_vision: bool) -> None:
        """One provider call against the photo budget, or the end of it.

        Raises VisionUnavailable when the budget is gone, so the turn's own
        handler gives the plain line: a photo that has already cost its two
        calls is not asked a third time."""
        if not needs_vision:
            return
        bud = _VISION_BUDGET.get()
        if bud is None:
            return
        if bud[0] <= 0:
            raise VisionUnavailable(provider="the photo call limit")
        bud[0] -= 1

    def _others_can_serve(self, p: Provider, vision: bool = False) -> bool:
        """Whether another configured entry could take this turn right now.

        A VISION TURN NEEDS ANOTHER ENTRY THAT CAN SEE (12-16): the check
        used to count any other entry, so with one vision entry and one text
        entry a single failed image benched the only thing that could read
        the next one - and every photo after the first in the same run came
        back "the vision provider failed"."""
        now = time.time()
        for q in self.cfg.providers:
            if q is p:
                continue
            if not q.enabled and not q.keyless:
                continue
            if not q.api_key() and not q.keyless:
                continue
            if self._down_until.get(q.name, 0) > now:
                continue
            return True
        return False

    # WHAT THE POOL KNOWS SURVIVES A RESTART (main 12-17). _down_until,
    # _setaside and _fails were created empty at construction, so a restart
    # forgot every cooldown: the next turn handed a 429'd key straight back to
    # the provider and re-climbed the ladder from its first rung. The record is
    # written whenever one of them changes and read once, when the store is
    # attached.
    #
    # WHAT IS NOT IN IT, AND WHY (main 12-17): _parked. A parked key stops
    # being tried "until the process restarts or he fixes it", and that restart
    # is the retry path for a key he has just fixed - persisting it would make
    # a fixed key stay parked until someone edited a file. _learn is not in it
    # either: the learned pace is a measurement and relearns.
    POOL_STATE_KEY = "llm_pool_state"

    def save_pool_state(self) -> None:
        """Write the deadlines and the failure streaks. Best-effort: a pool
        that cannot write its state still serves turns."""
        st = getattr(self, "usage_store", None)
        if st is None:
            return
        try:
            st.kv_set(self.POOL_STATE_KEY, json.dumps({
                "down_until": dict(self._down_until),
                "setaside": dict(self._setaside),
                "setaside_reason": dict(self._setaside_reason),
                "fails": {k: list(v) for k, v in self._fails.items()},
            }))
        except Exception as e:          # noqa: BLE001 - never blocks a turn
            cb = getattr(self, "trace_cb", None)
            if cb:
                try:
                    cb("pool_state_save_failed", err=type(e).__name__)
                except Exception:
                    pass

    def _save_cleared_streak(self) -> None:
        """A success resets the ladder, so the record hears it too.

        THE CLEAR WAS NEVER WRITTEN (row 89, 12-19): _fail saved the streak
        on every failure and the success that popped it saved nothing, so a
        key that 429'd once and then served for hours came back from a
        restart still on its old rung - the next 429 got five minutes instead
        of one, and a key that had reached the third rung before recovering
        was parked on its first failure after the restart. Written only when something was
        cleared, so a healthy key's turn costs no store write.
        Pinned by tests/test_row_89_pool.py::
        test_a_key_that_recovered_does_not_come_back_with_its_old_streak."""
        self.save_pool_state()

    def load_pool_state(self) -> None:
        """Read it back: absolute deadlines, expired ones dropped, and only the
        keys that still exist in config.

        A cooldown that restarts its clock on every boot is worse than one that
        is forgotten - it can extend for ever across restarts - so what is
        stored is the epoch it ends at, not how long it was. A key removed from
        config must not be resurrected by the record, and a key added since
        must not inherit an old deadline."""
        st = getattr(self, "usage_store", None)
        if st is None:
            return
        try:
            raw = st.kv_get(self.POOL_STATE_KEY, "")
            data = json.loads(raw) if raw else {}
        except Exception:
            return
        if not isinstance(data, dict):
            return
        try:
            names = {p.name for p in self.cfg.providers}
        except Exception:
            names = set()
        now = time.time()

        def _num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0

        for name, until in (data.get("down_until") or {}).items():
            if name in names and _num(until) > now:
                self._down_until[name] = _num(until)
        for name, until in (data.get("setaside") or {}).items():
            if name in names and _num(until) > now:
                self._setaside[name] = _num(until)
                why = (data.get("setaside_reason") or {}).get(name)
                if why:
                    self._setaside_reason[name] = str(why)
        for name, pair in (data.get("fails") or {}).items():
            if name not in names or not isinstance(pair, (list, tuple)) \
                    or len(pair) != 2:
                continue
            n, ts = int(_num(pair[0])), _num(pair[1])
            # THE STREAK IS THE RUNG, NOT THE CLOCK (main 12-17): a key that had
            # climbed to the 900-second rung comes back at 900, not at 60, so
            # the count is restored with its timestamp and the 24h-clean rule
            # still applies to it.
            if n > 0 and ts and now - ts <= 86400:
                self._fails[name] = (n, ts)

    def _fail(self, p: Provider, kind: str, server_wait: float = 0) -> float:
        """Record a failure and set the cooldown, escalating per consecutive
        failure: 1m, 5m, 15m, capped at 1h (OpenClaw model-failover /
        PicoClaw cooldown.go). A server Retry-After wins over the ladder.
        Billing/quota errors disable the provider for hours. The ladder
        resets after 24h clean or on any success (cleared by the caller).
        Cooldowns are per provider+model: each config entry is one pair."""
        key = p.name
        self._down_kind[key] = ("quota" if kind in ("429", "billing")
                                else "fault")
        cb = getattr(self, "trace_cb", None)
        if cb:
            try:        # survey 16: counted per provider in the rollup
                cb("provider_error", provider=p.name, kind=kind)
            except Exception:
                pass
        now = time.time()
        n, last = self._fails.get(key, (0, 0))
        if now - last > 86400:
            n = 0                       # 24h clean: forget the streak
        n += 1
        self._fails[key] = (n, now)
        self.save_pool_state()
        # A BENCH IS ONLY USEFUL IF SOMEONE ELSE CAN TAKE THE TURN (12-15):
        # benching the only entry that could serve turns a recoverable
        # failure into a turn that waits out a cooldown it caused itself
        # (integration run: an empty answer benched the single provider,
        # all_providers_cooling wait=40, and the retry had nowhere to go).
        # The failure is still counted above and still traced.
        if kind == "billing":
            wait = 4 * 3600.0
        elif server_wait > 0:
            wait = server_wait          # the server said when to come back
        else:
            base = p.cooldown_429 if kind == "429" else p.cooldown_5xx
            ladder = (60, 300, 900, 3600)
            wait = float(max(base, ladder[min(n - 1, 3)]))
        # A KEY THAT KEEPS FAILING IS PARKED, WITH THE REASON: a rejected key
        # never recovers on its own, and one that spent the whole ladder four
        # times running is not a candidate either. It stops being tried until
        # the process restarts or he fixes it, and the report says which key
        # and why, so the pool does not quietly shrink to the one key that
        # still answers.
        if kind == "billing" or n >= 4:
            why = ("bad API key" if kind == "billing"
                   else f"{kind} {n} times in a row")
            self.__dict__.setdefault("_parked", {})[key] = why
            self._down_reason[key] = f"parked: {why}"
            cb = getattr(self, "trace_cb", None)
            if cb:
                try:
                    cb("key_parked", provider=p.name, why=why)
                except Exception:
                    pass
        if not self._others_can_serve(p):
            # the ladder is still computed and the streak still counted, so
            # the key's health is on record; only the cooldown is withheld
            self._down_reason[p.name] = f"{kind} (only provider, not benched)"
            self.__dict__.setdefault("_last_wait", {})[key] = wait
            return 0.0
        self._down_until[key] = now + wait
        self.save_pool_state()
        return wait

    # ---- learned pace: no assumed rate limits ----
    # A provider's pace is its configured rpm (the owner's number), else a
    # conservative start (cfg.pace_start_rpm). A 429 cuts it (pace_down,
    # never below pace_floor_rpm); a streak of successes eases it up
    # (pace_up) toward the configured rpm, or without a ceiling until the
    # next 429. The learned value lives in memory and relearns after a
    # restart.

    def _pcfg(self, name: str, default):
        return getattr(self.cfg, name, default)

    def _rate_of(self, p: Provider) -> float:
        st = self._learn.get(p.name)
        if st is not None:
            return st["rate"]
        if p.rpm > 0:
            return float(p.rpm)
        if _is_local(p.base_url):
            return _OPEN                     # your own machine: no vendor limit
        return float(self._pcfg("pace_start_rpm", 20))

    def pace_of(self, p: Provider) -> float:
        """Current calls per minute for a provider (for status and the
        worker auto-scale)."""
        return self._rate_of(p)

    #: a per-minute limit is never sat out longer than this, however many
    #: 429s arrive: half an hour of a working box for a limit that clears in
    #: sixty seconds is the box blaming the provider for our own arithmetic
    #: (main 12-16).
    SETASIDE_CAP_S = 300.0

    def _window_of(self, p: Provider, retry_after: float = 0.0):
        """How long this entry's own limit runs, and what to call it.

        The number comes from the provider: its Retry-After, or its daily cap
        when that is what is spent. When nothing is known the answer is a
        minute, because a short backoff that fails costs one more request
        while a long one costs him a box that cannot answer."""
        now = time.time()
        try:
            rpd = float(getattr(p, "rpd", 0) or 0)
        except (TypeError, ValueError):
            rpd = 0.0
        if rpd and len(self._win_day.get(p.name, [])) >= rpd:
            return max(60.0, 86400.0 - (now % 86400.0)), "daily"
        if retry_after and retry_after > 0:
            return (float(retry_after),
                    "minute" if retry_after <= 120 else "window")
        last = max(0.0, self._down_until.get(p.name, 0) - now)
        if last:
            return last, ("minute" if last <= 120 else "window")
        # nothing tells us the window: "unknown", so the sentence does not
        # attribute our own default to the provider (main 12-16)
        return 60.0, "unknown"

    @staticmethod
    def _when(until: float) -> str:
        """A clock time, with the day named when the wait crosses midnight.

        "out until about 18:30" on a daily window can mean tomorrow, and a
        sentence that leaves the day out is the same defect as the constant:
        our number read as theirs (main 12-16)."""
        # HIS CLOCK (main 12-16): "tomorrow at 09:00" was computed in the
        # box's zone, so the sentence could name the wrong day as well as the
        # wrong hour.
        from .dates import day_in, fmt_in, zone
        tz = zone()
        clock = fmt_in(tz, until, "%H:%M")
        if day_in(tz, until) == day_in(tz, time.time()):
            return "about " + clock
        if day_in(tz, until) == day_in(tz, time.time() + 86400):
            return "about " + clock + " tomorrow"
        return "about " + clock + " on " + fmt_in(tz, until, "%d %b")

    def _count_429(self, p: Provider, retry_after: float = 0.0) -> None:
        """A key that is rate limited over and over is set aside for as long
        as its own limit runs. Retrying it every turn is how one exhausted key
        holds up the whole chain; sitting it out for half an hour is how a
        working box went dead on a limit that resets every minute (main
        12-16)."""
        n = self._key_429s.get(p.name, 0) + 1
        self._key_429s[p.name] = n
        after = int(getattr(self.cfg, "key_setaside_after", 3) or 3)
        if n < after:
            return
        window, kind = self._window_of(p, retry_after)
        secs = window * (2 ** max(0, n - after))
        if kind != "daily":
            secs = min(secs, max(window, self.SETASIDE_CAP_S))
        until = time.time() + secs
        self._setaside[p.name] = until
        self.save_pool_state()
        when = self._when(until)
        if kind == "daily":
            said = (f"rate limited {n} times in a row and its daily cap is "
                    f"spent, so it is out until {when}")
        elif kind == "unknown":
            # the minute is ours, not theirs: say the time and no owner
            said = f"rate limited {n} times in a row, out until {when}"
        else:
            said = (f"rate limited {n} times in a row, out until {when}"
                    f" (its own {kind} limit)")
        self._setaside_reason[p.name] = said
        self._down_reason[p.name] = said
        if kind == "daily":
            self._key_out_events.append(
                {"label": p.name, "until": until, "light": bool(p.light)})
            hook = self.on_key_out
            if callable(hook):
                try:
                    hook()
                except Exception:
                    pass        # the event stays queued for the next look

    def take_key_out_events(self) -> list[dict]:
        """The spent-cap events not yet said, oldest first; taking empties it."""
        out, self._key_out_events = list(self._key_out_events), []
        return out

    def fallback_for(self, label: str) -> tuple[str, bool]:
        """The entry that serves in place of `label`: its config name and
        whether it is a light (smaller) entry; ("", False) when nothing can.
        Same tier first, as the chain itself would pick."""
        me = next((p for p in self.cfg.providers if p.name == label), None)
        tier = bool(me.light) if me is not None else False
        for light in (tier, not tier):
            try:
                cands = self._available_inner(light, honor_pin=False)
            except Exception:
                cands = []
            for p in cands:
                if p.name != label and (p.api_key() or p.keyless):
                    return p.name, bool(p.light)
        return "", False

    def key_report(self) -> str:
        """How many keys each provider pool has usable right now, and why
        each one that is out is out. Never a key value: an entry is named by
        its config name."""
        from . import keys as _keys
        now = time.time()
        # a timed set-aside is this branch's own state; folding it into the
        # parked map is what keeps the report from calling it usable
        parked = dict(self.__dict__.get("_parked") or {})
        for name, until in (self._setaside or {}).items():
            if until > now:
                parked[name] = "out until " + self._when(until)
        rows = _keys.describe(self.cfg.providers, self._down_until, parked,
                              now, enabled=lambda p: p.enabled)
        return _keys.report_line(rows)

    def refused_line(self) -> str:
        """Which entries answered 429 since the last served call, or ""."""
        names = sorted(getattr(self, "_refused", ()) or ())
        return "rate-limited (429) on " + ", ".join(names) if names else ""

    def cooling_kind(self) -> str:
        """Why every key is sitting out, for the sentence that explains it.

        "quota" when every provider with a live cooldown went down on a rate
        limit or a cap, "unavailable" when any of them failed outright. An
        outage made of 5xxs lands here too, because a 5xx sets a cooldown -
        that is exactly how it used to read as a quota he could wait out.
        """
        now = time.time()
        kinds = {self._down_kind.get(p.name, "fault")
                 for p in self.cfg.providers
                 if self._down_until.get(p.name, 0) > now}
        return "quota" if kinds == {"quota"} else "unavailable"

    def pool_line(self) -> str:
        """One line, in plain words, when every key is limited: how many are
        set aside and how long the wait is. Empty when something can serve."""
        now = time.time()
        live = [p for p in self.cfg.providers
                if p.enabled and (p.api_key() or p.keyless)
                and self._setaside.get(p.name, 0) <= now
                and self._down_until.get(p.name, 0) <= now]
        if live:
            return ""
        keys = [p for p in self.cfg.providers
                if self._setaside.get(p.name, 0) > now]
        cooling = [p for p in self.cfg.providers
                   if self._down_until.get(p.name, 0) > now]
        if not keys and not cooling:
            return ""
        waits = [self._setaside.get(p.name, 0) for p in keys] + \
                [self._down_until.get(p.name, 0) for p in cooling]
        wait = max(0.0, min(waits) - now) if waits else 0.0
        mins = int(round(wait / 60)) if wait >= 60 else 0
        when = (f"about {mins} minute{'s' if mins != 1 else ''}"
                if mins else f"{int(max(wait, 1))} seconds")
        bits = []
        if keys:
            _until = min(self._setaside.get(p.name, 0) for p in keys)
            bits.append(f"{len(keys)} key{'s' if len(keys) != 1 else ''} out "
                        f"until " + self._when(_until))
        if cooling:
            bits.append(f"{len(cooling)} cooling off")
        return (f"every key is rate limited right now ({'; '.join(bits)}); "
                f"the next one is usable in {when}")

    def _learn_429(self, p: Provider) -> None:
        # EVERY 429 PASSES THROUGH HERE (main 12-16), whichever loop caught it:
        # the inner call path raises _RateLimited and the outer loop is not
        # always the one that handles it, so this is the only place a marker
        # can be set that the sentence below is guaranteed to see.
        self._refused = getattr(self, "_refused", set())
        self._refused.add(p.name)
        cur = self._rate_of(p)
        if cur >= _OPEN:                      # a local server that said 429
            cur = float(self._pcfg("pace_start_rpm", 20))
        floor = float(self._pcfg("pace_floor_rpm", 2))
        st = self._learn.setdefault(p.name, {"rate": cur, "ok": 0})
        st["ok"] = 0
        now = time.time()
        # one cut per window: a burst of 429s from calls already in
        # flight is one signal, not several
        if now - st.get("down_ts", 0.0) < float(
                self._pcfg("pace_down_gap_s", 30)):
            return
        st["down_ts"] = now
        st["rate"] = max(floor, cur * float(self._pcfg("pace_down", 0.5)))
        # the bucket keeps at most one token: the next call is allowed,
        # the ones after it come at the lower pace
        tokens, _ts = self._bucket.get(p.name, (1.0, time.time()))
        self._bucket[p.name] = (min(tokens, 1.0), time.time())

    def _learn_ok(self, p: Provider) -> None:
        self._refused = set()
        st = self._learn.get(p.name)
        if st is None:
            st = self._learn.setdefault(
                p.name, {"rate": self._rate_of(p), "ok": 0})
        st["ok"] += 1
        if st["ok"] < int(self._pcfg("pace_ok_streak", 10)):
            return
        st["ok"] = 0
        up = max(st["rate"] * float(self._pcfg("pace_up", 1.25)),
                 st["rate"] + 1)
        if p.rpm > 0:
            up = min(up, float(p.rpm))        # the owner's number is the ceiling
        st["rate"] = up

    def _bucket_wait(self, p: Provider, bg: bool = False) -> float:
        """Seconds until this provider's token bucket holds one token,
        without consuming. Capacity = the current pace, refill pace/60
        per second."""
        r = self._rate_of(p)
        now = time.time()
        key = f"{p.name}:bg" if bg else p.name
        tokens, ts = self._bucket.get(key, (r, now))
        tokens = min(r, tokens + (now - ts) * (r / 60.0))
        return 0.0 if tokens >= 1.0 else (1.0 - tokens) * 60.0 / r

    def _headroom(self, p: Provider, bg: bool = False) -> float:
        """Tokens this provider's own bucket has left, as a fraction of its
        rate: 1.0 is untouched, 0.0 means it would have to wait now."""
        r = self._rate_of(p) or 1.0
        key = f"{p.name}:bg" if bg else p.name
        tokens, ts = self._bucket.get(key, (r, time.time()))
        tokens = min(r, tokens + (time.time() - ts) * (r / 60.0))
        return tokens / r if r else 0.0

    async def _pace(self, p: Provider, bg: bool = False) -> None:
        """Wait for and consume one bucket token before a request.

        Background work draws from its OWN bucket (12-15): a memory-extraction
        call spending a serving key's token left that key just under a full
        token, so it lost the headroom comparison on every front turn that
        followed and never served the chat at all - measured, four keys, the
        first one only ever built for the background lane.
        """
        key = f"{p.name}:bg" if bg else p.name
        while True:
            r = self._rate_of(p)
            now = time.time()
            tokens, ts = self._bucket.get(key, (r, now))
            tokens = min(r, tokens + (now - ts) * (r / 60.0))
            if tokens >= 1.0:
                self._bucket[key] = (tokens - 1.0, now)
                return
            self._bucket[key] = (tokens, now)
            await asyncio.sleep((1.0 - tokens) * 60.0 / r)

    def _blocked_reasons(self, light: bool = False,
                         background: bool = False,
                         blind: set | None = None) -> dict:
        """Why each entry cannot take this call right now.

        THE COOLDOWN OUTLIVED ITS REASON (main 12-16). This map used to be built
        from _down_until alone. Once the cooldown expired while the pool was
        still blocked - by a parked key, a set-aside, a spent budget, a missing
        key - the event went out with reasons={}, and on his box that was
        fifty-five lines in five minutes reading
        {"event": "all_providers_cooling", "wait": 5, "reasons": {}}: something
        is wrong and it will not say what.

        So the reasons come from the same predicates that decide candidacy, and
        a blocked pool with nothing recorded says so in words rather than
        handing over an empty map that reads as nothing at all."""
        now = time.time()
        out = {}
        for p in self.cfg.providers:
            why = ""
            # THE SAME ORDER CANDIDACY USES (_available_inner, in the same
            # file). Two gates are often true at once, and the first one the
            # walk applies is the one that actually stopped the entry: a
            # provider that is disabled AND cooling is never used at all, so
            # reporting the cooldown would promise it recovers in 43 seconds
            # when it will never be a candidate. That is worse than a vague
            # line - it is an actively wrong one (main 12-16).
            # THE ENABLED CHECK HAS AN OVERRIDE IN CANDIDACY (main 12-16):
            # _available_inner admits a disabled entry when it is the worker's
            # preference or the pinned catalog entry, so bare "not enabled" is
            # not always the stopper - a disabled entry with a key is admitted,
            # and the gate that stopped it was the key. Read the same condition
            # rather than half of it.
            _admitted_when_off = (
                p.name == WORKER_PREF.get()
                or (self._pin is not None and p.catalog
                    and p.name == self._pin))
            if not p.enabled and not _admitted_when_off:
                why = "disabled"
            elif self._down_until.get(p.name, 0) > now:
                why = self._down_reason.get(p.name) or "cooling"
            elif self._setaside.get(p.name, 0) > now:
                why = "set aside after repeated failures"
            elif self.__dict__.get("_parked", {}).get(p.name):
                why = "parked: " + str(self._parked[p.name])
            elif background and (self.__dict__.get("_bg_down_until")
                                 or {}).get(p.name, 0) > now:
                why = "benched for background work"
            elif not p.api_key() and not p.keyless:
                why = "no key"
            elif blind and p.name in blind:
                why = "cannot read images"
            elif not self._within_budget(p):
                why = "over its budget for now"
            if why:
                out[p.name] = why
        if not out:
            out["?"] = ("the pool is blocked and no provider recorded a "
                        "reason: this is itself the finding")
        return out

    def _within_budget(self, p: Provider) -> bool:
        """Free tiers have daily and per-minute budgets: a provider that has
        spent one is skipped until the window slides past."""
        now = time.time()
        mn = self._win_min.setdefault(p.name, [])
        dy = self._win_day.setdefault(p.name, [])
        mn[:] = [(t, tok) for t, tok in mn if now - t < 60]
        dy[:] = [(t, tok) for t, tok in dy if now - t < 86400]
        if p.rpd and len(dy) >= p.rpd:
            return False
        if p.tpm and sum(tok for _, tok in mn) >= p.tpm:
            return False
        if p.tpd and sum(tok for _, tok in dy) >= p.tpd:
            return False
        return True

    def _apply_reasoning(self, p: Provider, body: dict) -> None:
        lvl = self.reasoning_level
        if FRONT_REASONING.get() is None:
            wl = WORKER_LEVEL.get()      # a sub-agent's own setting
            if wl and wl in (p.reasoning_levels or []):
                body["reasoning_effort"] = wl
            return                      # else the provider default
        if "openrouter" in (p.base_url or "").lower():
            # OpenRouter returns thinking only when asked, in its own shape
            body["include_reasoning"] = True
        if self.fast:
            return
        if lvl and lvl in (p.reasoning_levels or []):
            body["reasoning_effort"] = lvl
            if "openrouter" in (p.base_url or "").lower():
                body["reasoning"] = {"effort": lvl}
        elif LIGHT_TURN.get() and "none" in (p.reasoning_levels or []):
            # a simple-tier turn never buys reasoning: nemotron's default
            # is thinking-ON, and it can drown a one-line question in
            # 10-30s of reasoning_content before the first content byte
            # (live 12-09: 17k thinking chars / 27s on "when did the
            # berlin wall fall?"; reasoning_effort "none" answers in
            # 0.3s, verified against NIM)
            body["reasoning_effort"] = "none"
        elif (getattr(self.cfg, "front_reasoning_default", "") or "") \
                in (p.reasoning_levels or []) \
                and not WORKER_LEVEL.get():
            # A NON-LIGHT FRONT TURN DEFAULTS TO THE CHEAP EFFORT (12-15):
            # nemotron's default is thinking-on, and on the same prompt that
            # cost 25.3s and 1337 reasoning chunks against 0.6s and none
            # with "none", with the same tool decision either way. A
            # per-chat reasoning_level still wins above, a worker's own
            # level still wins, and a provider that does not list the level
            # is untouched.
            body["reasoning_effort"] = getattr(
                self.cfg, "front_reasoning_default")
        elif LIGHT_TURN.get() and "api.z.ai" in (p.base_url or ""):
            # GLM-4.5's documented thinking switch; the flash reserves
            # stream 70-200 reasoning chunks for a one-line answer
            # otherwise (live dogfood 12-09). NOT yet verified live:
            # z.ai was 429-saturated at probe time
            body["thinking"] = {"type": "disabled"}
        if body.get("reasoning_effort") == "none" \
                and "integrate.api.nvidia.com" in (p.base_url or ""):
            # NIM's own switch for this model, documented on the model page:
            # reasoning_effort alone left nemotron streaming reasoning with a
            # null content on some keys (12-15), which the empty-answer guard
            # then threw away. Belt and braces with the effort above.
            body["chat_template_kwargs"] = {"enable_thinking": False}

    def _record_usage(self, p: Provider, out: dict, sent=None) -> None:
        u = out.get("usage") or {}
        tok = int(u.get("total_tokens") or 0)
        pr = int(u.get("prompt_tokens") or 0)
        co = int(u.get("completion_tokens") or 0)
        t = self.totals
        t["requests"] += 1
        t["prompt"] += pr
        t["completion"] += co
        t["total"] += tok or (pr + co)
        bp = t["by_provider"].setdefault(
            p.name, {"requests": 0, "prompt": 0, "completion": 0,
                     "total": 0})
        bp["requests"] += 1
        bp["prompt"] += pr
        bp["completion"] += co
        bp["total"] += tok or (pr + co)
        now = time.time()
        self._win_min.setdefault(p.name, []).append((now, tok))
        self._win_day.setdefault(p.name, []).append((now, tok))
        if self.usage_store is None:
            return
        try:
            from . import usage as _usage
            u = out.get("usage") or {}
            pt = int(u.get("prompt_tokens") or 0)
            ct = int(u.get("completion_tokens") or 0)
            est = False
            if not (pt or ct):
                if tok:
                    ct = tok
                else:               # provider reported nothing: estimate
                    est = True
                    pt = sum(_msg_tokens(m) for m in (sent or []))
                    ct = _usage.estimate_tokens(
                        (out.get("content") or "")
                        + json.dumps(out.get("tool_calls") or []))
            tid, owner = _usage.CTX.get()
            _usage.record(self.usage_store, p, pt, ct, tid, owner, est)
            cb = getattr(self, "on_usage_notice", None)
            if cb:
                for kind in _usage.pending_notices(self.usage_store):
                    cb(kind)
        except Exception:
            pass                # accounting never breaks a reply

    egress_redacted = 0          # strings scrubbed on their way to a model

    # Providers that bill prompt caching and take an explicit cache_control
    # breakpoint. Every other route here caches on its own (OpenAI, DeepSeek)
    # or does not cache at all, and a stray cache_control field is a 400 on
    # those, so the field is only ever sent to these hosts.
    CACHE_HOSTS = ("api.anthropic.com",)
    # How long a written prompt cache lives on each of those hosts. We send
    # cache_control {"type": "ephemeral"} with no ttl field, which is
    # Anthropic's five-minute entry (row 142 folds an idle chat at its edge).
    CACHE_TTL_S = {"api.anthropic.com": 300.0}

    @staticmethod
    def _host(p: Provider) -> str:
        from urllib.parse import urlsplit
        try:
            return (urlsplit(p.base_url).hostname or "").lower()
        except Exception:
            return ""

    @staticmethod
    def _on_host(p: Provider, hosts) -> bool:
        host = LLM._host(p)
        return any(host == h or host.endswith("." + h) for h in hosts)

    @staticmethod
    def _prices_cache(p: Provider) -> bool:
        """Does this endpoint price a prompt-cache breakpoint?"""
        return LLM._on_host(p, LLM.CACHE_HOSTS)

    def _native_wanted(self, p: Provider) -> bool:
        """Should this turn go to Anthropic's own Messages API?"""
        return (bool(getattr(self.cfg, "anthropic_native", False))
                and p.name not in self._no_native
                and LLM._on_host(p, LLM.CACHE_HOSTS))

    @staticmethod
    def _cache_breakpoints(messages: list,
                           tools: list | None) -> tuple[list, list | None]:
        """The same request with the stable prefix marked cacheable.

        The system prompt and the tool list are the part of a turn that
        repeats word for word, so they are the part worth caching: the
        breakpoint goes on the last system message and on the last tool.
        The text is untouched, only its shape - a string becomes one text
        block, which is the shape the field is allowed on. Nothing is
        invented: with no system message there is no breakpoint.

        THE BREAKPOINT SITS AT THE END OF THE STABLE HEAD (issue 22). The
        provider caches everything up to the breakpoint and reuses it only
        when all of it matches, and the end of the system message is the
        turn's own values, the recalled memory and the summary, so a
        breakpoint there missed on every turn although the head before it is
        byte-identical. When the message carries the turn's line
        (prompts.NOW_HEAD, which agent._system_parts appends right after the
        voice) the string becomes two text blocks split exactly there, the
        breakpoint on the first: the head is cached and only the tail is read
        again. The two texts joined are the message, byte for byte. A message
        without that line is marked at its end, as before."""
        out = [dict(m) for m in messages]
        for m in reversed(out):
            if m.get("role") != "system":
                continue
            content = m.get("content")
            if isinstance(content, str) and content.strip():
                cut = content.find(_STABLE_HEAD_END)
                if cut > 0 and content[:cut].strip():
                    m["content"] = [
                        {"type": "text", "text": content[:cut],
                         "cache_control": {"type": "ephemeral"}},
                        {"type": "text", "text": content[cut:]}]
                else:
                    m["content"] = [{"type": "text", "text": content,
                                     "cache_control": {"type": "ephemeral"}}]
            elif isinstance(content, list) and content:
                last = dict(content[-1])
                if isinstance(last, dict):
                    last["cache_control"] = {"type": "ephemeral"}
                    m["content"] = list(content[:-1]) + [last]
            break
        if not tools:
            return out, tools
        marked = [dict(t) for t in tools]
        marked[-1] = dict(marked[-1], cache_control={"type": "ephemeral"})
        return out, marked

    def cache_ttl_s(self, name: str | None) -> float | None:
        """Seconds the prompt cache lives on the route this provider name is,
        or None: no such provider, or a route this box does not cache on (the
        owner turned prompt_cache off, the host does not price it, or it
        refused the field)."""
        if not name:
            return None
        p = next((x for x in self.cfg.providers if x.name == name), None)
        if p is None or not self._wants_cache(p):
            return None
        host = LLM._host(p)
        for h, ttl in LLM.CACHE_TTL_S.items():
            if host == h or host.endswith("." + h):
                return float(ttl)
        return None

    def _wants_cache(self, p: Provider) -> bool:
        """Should this call carry cache breakpoints at all: the owner has not
        turned it off, the provider prices them, and it has not already
        refused the field."""
        return (bool(getattr(self.cfg, "prompt_cache", True))
                and p.name not in self._no_cache
                and self._prices_cache(p))

    def _cacheable(self, p: Provider, messages: list,
                   tools: list | None) -> tuple[list, list | None]:
        """The messages and tools to send: marked when this provider prices
        the breakpoint and the owner has not turned it off."""
        if not self._wants_cache(p):
            return messages, tools
        return self._cache_breakpoints(messages, tools)

    # ---- Anthropic's own Messages API (anthropic_native) ----

    ANTHROPIC_VERSION = "2023-06-01"

    @staticmethod
    def _anthropic_body(p: Provider, messages: list, tools: list | None,
                        max_tokens: int | None, model: str) -> dict:
        """Our OpenAI-shaped turns, in the Messages API's shape.

        The system prompt is a field of its own there, a tool result is a user
        message carrying a tool_result block, and an assistant's tool call is
        a tool_use block. Nothing is invented: a message that maps to no block
        is dropped rather than sent as empty content, which the API rejects."""
        system = []
        out = []
        for m in messages:
            role = m.get("role")
            content = m.get("content")
            if role == "system":
                if isinstance(content, str) and content.strip():
                    system.append(content)
                elif isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "text" \
                                and b.get("text"):
                            system.append(str(b["text"]))
                continue
            if role == "tool":
                out.append({"role": "user", "content": [{
                    "type": "tool_result",
                    "tool_use_id": str(m.get("tool_call_id") or ""),
                    "content": str(content or "")}]})
                continue
            blocks = []
            if isinstance(content, str):
                if content:
                    blocks.append({"type": "text", "text": content})
            elif isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "text" \
                            and b.get("text"):
                        blocks.append({"type": "text", "text": str(b["text"])})
            for c in m.get("tool_calls") or []:
                fn = (c or {}).get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                blocks.append({"type": "tool_use",
                               "id": str((c or {}).get("id") or ""),
                               "name": str(fn.get("name") or ""),
                               "input": args if isinstance(args, dict) else {}})
            if not blocks:
                continue
            out.append({"role": "assistant" if role == "assistant"
                        else "user", "content": blocks})
        body = {"model": model, "max_tokens": max_tokens or p.max_tokens,
                "messages": out}
        if system:
            body["system"] = "\n\n".join(system)
        if tools:
            body["tools"] = [
                {"name": str((t.get("function") or {}).get("name") or ""),
                 "description": str(
                     (t.get("function") or {}).get("description") or ""),
                 "input_schema": (t.get("function") or {}).get("parameters")
                 or {"type": "object", "properties": {}}}
                for t in tools]
            body["tool_choice"] = {"type": "auto"}
        return body

    @staticmethod
    def _anthropic_result(data: dict) -> dict:
        """Their reply, in the shape the rest of the code already reads."""
        texts, calls = [], []
        for b in data.get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                texts.append(str(b.get("text") or ""))
            elif b.get("type") == "tool_use":
                calls.append({"id": str(b.get("id") or ""),
                              "type": "function",
                              "function": {
                                  "name": str(b.get("name") or ""),
                                  "arguments": json.dumps(
                                      b.get("input") or {})}})
        usage = data.get("usage") or {}
        return {"content": "".join(texts), "tool_calls": calls,
                "truncated": data.get("stop_reason") == "max_tokens",
                "usage": {"prompt_tokens": usage.get("input_tokens", 0),
                          "completion_tokens": usage.get("output_tokens", 0)}}

    async def _call_anthropic(self, p: Provider, messages: list,
                              tools: list | None, max_tokens: int | None,
                              light: bool = False,
                              background: bool = False) -> dict:
        body = self._anthropic_body(p, messages, tools, max_tokens,
                                    self._model_of(p))
        r = await self._client.post(
            p.base_url.rstrip("/") + "/messages",
            headers={"x-api-key": p.api_key(),
                     "anthropic-version": self.ANTHROPIC_VERSION,
                     "Content-Type": "application/json"},
            json=body, timeout=p.timeout)
        if r.status_code == 429:
            # THE BODY IS THE REASON, AND THIS PATH DROPPED IT (12-17): the
            # OpenAI-compatible path parses the 429 body for a daily-cap slug
            # and the native one read only the Retry-After header, so a
            # provider that says "free-models-per-day" in the body and sends
            # no header was reported as a short wait instead of the cap that
            # is the reason. Same call as the other path, so the two cannot
            # disagree.
            _dw = _daily_cap_wait(r.text)
            raise _RateLimited(
                p.name,
                retry_after=max(_retry_after_secs(r), _dw),
                message=_err_words(p, r.text), daily=_dw > 0)
        # THE SAME SPLIT THE COMPATIBLE PATH MAKES (12-18). This arm sent
        # every non-200 except 429 to _BadResponse, which the chain counts as
        # a 5xx: a rejected key was retried in place, benched on the 5xx
        # cooldown and reported as an error note instead of "bad API key",
        # and a 400 that said the prompt was too long never reached the
        # caller that trims and retries. The two paths cannot disagree about
        # what a status means, so the classes are raised here as they are
        # there.
        if r.status_code == 402:
            raise _BillingError(f"{p.name} 402 payment/credits")
        if r.status_code in (401, 403):
            txt = (r.text or "").lower()
            if "insufficient" in txt or "billing" in txt or "quota" in txt:
                raise _BillingError(f"{p.name} {r.status_code} quota/billing")
            raise _AuthError(f"{p.name} {r.status_code}: bad API key")
        if r.status_code in (500, 502, 503, 504):
            raise _ServerError(f"{p.name} {r.status_code}",
                               status=r.status_code,
                               retry_after=_retry_after_secs(r))
        if r.status_code == 400:
            raise _classify_400(p.name, _err_body(p, r.text))
        if r.status_code in (404, 409, 413, 422):
            _body = _err_body(p, r.text)
            raise _RequestError(f"{p.name} {r.status_code}: {_body}",
                                r.status_code, _body)
        if r.status_code != 200:
            raise _BadResponse(
                f"{p.name} native {r.status_code}: {_err_body(p, r.text)}")
        out = self._anthropic_result(r.json())
        if not out["content"] and not out["tool_calls"]:
            raise _EmptyCompletion(f"{p.name} returned an empty completion")
        return out

    # ---- Gemini's own generateContent API (gemini_native) ----

    # Ported from zeroclaw's crates/zeroclaw-providers/src/gemini.rs, read
    # 12-17 at 6b22800: the request envelope (contents / systemInstruction /
    # generationConfig with camelCase field names), the role mapping
    # (assistant -> "model"), the rule that a request may not end on a model
    # turn so a continuation turn is appended, the text-part extraction that
    # skips `thought: true` parts, and the usageMetadata field names. Their
    # provider sends no function declarations, so the tool shape here is the
    # documented generateContent contract (tools[].functionDeclarations plus
    # toolConfig) and not a port; this commit says so.
    GEMINI_HOSTS = ("generativelanguage.googleapis.com",)

    def _gemini_wanted(self, p: Provider) -> bool:
        """Should this turn go to Gemini's own generateContent API?"""
        return (bool(getattr(self.cfg, "gemini_native", False))
                and p.name not in self._no_native
                and LLM._on_host(p, LLM.GEMINI_HOSTS))

    @staticmethod
    def _gemini_body(p: Provider, messages: list, tools: list | None,
                     max_tokens: int | None, model: str) -> dict:
        """Our OpenAI-shaped turns, in generateContent's shape.

        The system prompt is a field of its own there, an assistant turn is
        role "model", a tool result is a user turn carrying a
        functionResponse, and an assistant's tool call is a functionCall
        part. A functionResponse is keyed by the function's NAME, which our
        tool rows do not carry, so the names are read off the assistant turn
        that made the call."""
        system = []
        names: dict = {}                 # tool_call id -> function name
        contents = []
        for m in messages:
            role = m.get("role")
            content = m.get("content")
            if role == "system":
                if isinstance(content, str) and content.strip():
                    system.append(content)
                elif isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "text" \
                                and b.get("text"):
                            system.append(str(b["text"]))
                continue
            if role == "tool":
                name = (str(m.get("name") or "")
                        or names.get(str(m.get("tool_call_id") or ""), "")
                        or "tool")
                contents.append({"role": "user", "parts": [{
                    "functionResponse": {
                        "name": name,
                        "response": {"result": str(content or "")}}}]})
                continue
            parts = []
            if isinstance(content, str):
                if content:
                    parts.append({"text": content})
            elif isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "text" \
                            and b.get("text"):
                        parts.append({"text": str(b["text"])})
            for c in m.get("tool_calls") or []:
                fn = (c or {}).get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                cid = str((c or {}).get("id") or "")
                if cid:
                    names[cid] = str(fn.get("name") or "")
                parts.append({"functionCall": {
                    "name": str(fn.get("name") or ""),
                    "args": args if isinstance(args, dict) else {}}})
            if not parts:
                continue
            contents.append({"role": "model" if role == "assistant"
                             else "user", "parts": parts})
        # Gemini rejects a request whose last turn is a model turn (a
        # continuation, a restored session, a steering turn); the model turns
        # are the context it must see, so a user turn is appended rather than
        # dropping them. No turns at all still needs one to anchor on.
        if not contents:
            contents.append({"role": "user", "parts": [{"text": "[continue]"}]})
        elif contents[-1]["role"] == "model":
            contents.append({"role": "user", "parts": [{"text": "[continue]"}]})
        body = {"contents": contents,
                "generationConfig": {
                    "maxOutputTokens": int(max_tokens or p.max_tokens),
                    "temperature": 0.4}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
        if tools:
            decls = []
            for t in tools:
                fn = (t.get("function") or {})
                decls.append({
                    "name": str(fn.get("name") or ""),
                    "description": str(fn.get("description") or ""),
                    "parameters": fn.get("parameters")
                    or {"type": "object", "properties": {}}})
            body["tools"] = [{"functionDeclarations": decls}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        return body

    @staticmethod
    def _gemini_result(data: dict) -> dict:
        """Their reply, in the shape the rest of the code already reads."""
        texts, calls = [], []
        cands = data.get("candidates") or []
        first = cands[0] if cands and isinstance(cands[0], dict) else {}
        for part in ((first.get("content") or {}).get("parts") or []):
            if not isinstance(part, dict) or part.get("thought"):
                continue
            if isinstance(part.get("text"), str):
                texts.append(part["text"])
            fc = part.get("functionCall")
            if isinstance(fc, dict):
                calls.append({"id": "call_" + str(len(calls)),
                              "type": "function",
                              "function": {
                                  "name": str(fc.get("name") or ""),
                                  "arguments": json.dumps(fc.get("args") or {})}})
        usage = data.get("usageMetadata") or {}
        return {"content": "".join(texts), "tool_calls": calls,
                "truncated": first.get("finishReason") == "MAX_TOKENS",
                "usage": {"prompt_tokens": usage.get("promptTokenCount", 0),
                          "completion_tokens": usage.get(
                              "candidatesTokenCount", 0)}}

    async def _call_gemini(self, p: Provider, messages: list,
                           tools: list | None, max_tokens: int | None,
                           light: bool = False,
                           background: bool = False) -> dict:
        model = self._model_of(p)
        if model.startswith("models/"):
            model = model[len("models/"):]
        body = self._gemini_body(p, messages, tools, max_tokens, model)
        r = await self._client.post(
            p.base_url.rstrip("/") + f"/models/{model}:generateContent",
            headers={"x-goog-api-key": p.api_key(),
                     "Content-Type": "application/json"},
            json=body, timeout=p.timeout)
        if r.status_code == 429:
            _dw = _daily_cap_wait(r.text)
            raise _RateLimited(
                p.name,
                retry_after=max(_retry_after_secs(r), _dw),
                message=_err_words(p, r.text), daily=_dw > 0)
        if r.status_code == 402:
            raise _BillingError(f"{p.name} 402 payment/credits")
        if r.status_code in (401, 403):
            raise _AuthError(f"{p.name} native {r.status_code}: bad API key")
        if r.status_code != 200:
            raise _BadResponse(
                f"{p.name} native {r.status_code}: {_err_body(p, r.text)}")
        out = self._gemini_result(r.json())
        if not out["content"] and not out["tool_calls"]:
            raise _EmptyCompletion(f"{p.name} returned an empty completion")
        return out

    def _egress(self, messages: list) -> list:
        """Nothing secret goes to a provider: scrub the payload last."""
        from .redact import scrub_messages
        out, n = scrub_messages(messages)
        if n:
            self.egress_redacted += n
        return out

    async def _call(self, p: Provider, messages: list, tools: list | None,
                    max_tokens: int | None, on_delta=None,
                    first_byte: asyncio.Event | None = None,
                    activity: list | None = None,
                    no_content_cap: float | None = None,
                    light: bool = False,
                    background: bool = False) -> dict:
        # ONE SPEND PER REQUEST THAT CARRIES A PHOTO (12-16): counted where
        # the call is actually made, so the chain's own in-place retry inside
        # one provider turn cannot spend the budget twice over.
        if _VISION_CALL.get():
            self._spend_vision(True)
        if on_delta is not None:
            return await self._call_stream(p, messages, tools, max_tokens,
                                           on_delta, first_byte=first_byte,
                                           activity=activity,
                                           no_content_cap=no_content_cap,
                                           light=light,
                                           background=background)
        marked = self._wants_cache(p)
        messages = self._egress(messages)
        if self._native_wanted(p):
            try:
                return await self._call_anthropic(p, messages, tools,
                                                  max_tokens, light=light,
                                                  background=background)
            except (_AuthError, _BillingError, _RateLimited,
                    _ContextTooLong):
                # WHAT THE CLASS MEANS, THE CHAIN ALREADY KNOWS (12-18). These
                # four are not shape failures: a rejected key, a spent
                # account, a rate limit with the wait the provider asked for,
                # and a prompt the caller can trim and resend. Swallowing them
                # here spent a second request on the compatible route with the
                # same key, made the native 429's body unreachable, and
                # disabled native mode for the process on one answer.
                raise
            except Exception:
                # a native shape that does not work must never cost him the
                # turn: send the same turn the compatible way, and do not try
                # this provider natively again in this process
                self._no_native.add(p.name)
        elif self._gemini_wanted(p):
            try:
                return await self._call_gemini(p, messages, tools,
                                               max_tokens, light=light,
                                               background=background)
            except Exception:
                # same rule as the Anthropic path: a rejected native shape
                # costs one fallback call, never the turn
                self._no_native.add(p.name)
        plain_messages, plain_tools = messages, tools
        messages, tools = self._cacheable(p, messages, tools)
        body = {
            "model": self._model_of(p),
            "messages": messages,
            "max_tokens": max_tokens or p.max_tokens,
            "temperature": 0.4,
        }
        self._apply_reasoning(p, body)
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        r = await self._client.post(
            p.base_url.rstrip("/") + "/chat/completions",
            headers=p.auth_headers() | {"Content-Type": "application/json"},
            json=body,
            timeout=p.timeout,
        )
        if r.status_code == 200 and first_byte is not None \
                and not first_byte.is_set():
            first_byte.set()              # TTFB: the hedge race reads this
        if r.status_code == 429:
            _dw = _daily_cap_wait(r.text)
            raise _RateLimited(p.name, retry_after=max(
                _retry_after_secs(r), _dw),
                message=_err_words(p, r.text), daily=_dw > 0)
        if r.status_code == 402:
            raise _BillingError(f"{p.name} 402 payment/credits")
        if r.status_code in (401, 403):
            txt = r.text.lower()
            if "insufficient" in txt or "billing" in txt or "quota" in txt:
                raise _BillingError(
                    f"{p.name} {r.status_code} quota/billing")
            raise _AuthError(f"{p.name} {r.status_code}: bad API key")
        if r.status_code in (500, 502, 503, 504):
            raise _ServerError(f"{p.name} {r.status_code}",
                               status=r.status_code,
                               retry_after=_retry_after_secs(r))
        if r.status_code == 400 and marked:
            # the endpoint may not take a cache breakpoint at all: remember
            # that, and send the same turn once more without one. This is a
            # rejected shape, not a failed call, so it is not his turn lost.
            self._no_cache.add(p.name)
            return await self._call(p, plain_messages, plain_tools, max_tokens,
                                    on_delta=None, first_byte=first_byte,
                                    activity=activity,
                                    no_content_cap=no_content_cap,
                                    light=light, background=background)
        if r.status_code == 400:
            raise _classify_400(p.name, _err_body(p, r.text))
        if r.status_code in (404, 409, 413, 422):
            body = _err_body(p, r.text)
            raise _RequestError(
                f"{p.name} {r.status_code}: {body}", r.status_code, body)
        if r.status_code != 200:
            raise _BadResponse(
                f"{p.name} {r.status_code}: {_err_body(p, r.text)}")

        # A PROVIDER THAT IGNORES stream=false IS ANSWERING, NOT FAILING (main
        # 12-17, measured): a 200 whose body is an event stream, on a request
        # that asked for one JSON answer, fell through to r.json(), raised
        # "malformed: non-JSON body", and a _BadResponse is classified 5xx -
        # so the chain retried it once, benched the key for the 5xx cooldown,
        # and the turn ended with "all my models are rate-limited" on a
        # provider that had just answered. Measured against a server that
        # streams at every POST: 2 POSTs, down_reason "_BadResponse: p1
        # malformed: non-JSON body", AllProvidersDown retry 300s. Some
        # providers stream whatever the flag says, so the answer is in the
        # body and it is read here instead of being counted as a fault. The
        # content type is the signal, and a body that starts with a data
        # frame is the same thing from a provider that mislabels it.
        # A TEST'S RESPONSE DOUBLE MAY CARRY ONLY .json() (main 12-17): six
        # prompt-cache tests reddened twice on this branch because their
        # FakeResp has neither headers nor text, and this is the branch point
        # where a new response shape is read. The getattr calls below are not
        # defensive noise - a real httpx response always has both, a test
        # double may have neither - so do not "tidy" them into attribute
        # access: that is exactly what broke those tests.
        _headers = getattr(r, "headers", None)
        _ctype = ""
        if _headers is not None:
            try:
                _ctype = str(_headers.get("content-type") or "").lower()
            except AttributeError:
                _ctype = ""
        _text = getattr(r, "text", "") or ""
        if "text/event-stream" in _ctype \
                or _text.lstrip().startswith("data:"):
            return self._sse_completion(p, _text)

        try:
            data = r.json()
        except ValueError as e:
            # AN EMPTY 200 IS NOT A MALFORMED BODY (main 12-17): the provider
            # answered with nothing, which is the same fact as a completion
            # with no content - a short retry and an honest "empty answer",
            # not a five minute 5xx bench. Measured before this: 2 POSTs,
            # down_reason "malformed: non-JSON body", AllProvidersDown 300s.
            if not _text.strip():
                raise _EmptyCompletion(
                    f"{p.name} returned an empty body") from e
            # WHAT IT IS, NOT "MALFORMED" (main 12-17): a 200 that is not
            # JSON is a page from something in front of the provider - a WAF,
            # a proxy, a captive portal - and saying so is the difference
            # between a fault a reader can act on and one they cannot. The
            # sentence leads with it because a stored reason is cut short.
            _head = _text.lstrip()[:1]
            _what = ("an HTML page" if _head == "<" else "a non-JSON body")
            raise _BadResponse(
                f"{p.name} 200 {_what}, not a completion: something in "
                f"front of the provider ({_ctype or 'no content type'})"
            ) from e
        if isinstance(data, dict) and data.get("error") \
                and not data.get("choices"):
            raise _provider_error_200(p, data)
        _foreign = _foreign_envelope(data) if isinstance(data, dict) else None
        if _foreign is not None:
            cb = getattr(self, "trace_cb", None)
            if cb:
                try:
                    cb("foreign_envelope_read", provider=p.name)
                except Exception:
                    pass
            return _foreign
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise _BadResponse(f"{p.name} malformed: {json.dumps(data)[:200]}") from e
        content = msg.get("content") or ""
        calls = msg.get("tool_calls") or []
        if not calls and _LEAK_MARK.search(content):
            content, calls = recover_leaked_calls(content)
        if is_void_text(content) and not calls:
            # a reasoning model can spend a small cap on thinking and
            # answer 200 with nothing; the caller must not treat that as
            # a provider failure
            _e = _EmptyCompletion(f"{p.name} returned an empty completion")
            # WHAT IT SPENT THE BUDGET ON, so the sentence he reads can say
            # it rather than "answered nothing" (main 12-17)
            _e.reasoning = _reasoning_of(msg)
            raise _e
        cut = (data["choices"][0].get("finish_reason") == "length"
               and not calls)
        res = {"content": content, "tool_calls": calls,
               "truncated": cut, "usage": data.get("usage") or {}}
        rs = _reasoning_of(msg)
        if rs:
            res["reasoning"] = rs
        return res

    def _sse_completion(self, p: Provider, text: str) -> dict:
        """A normal completion assembled from an event-stream body.

        The streaming path reads these frames off a socket as they land; this
        reads the same frames from a body that has already arrived, because a
        provider that streams when it was asked for one answer must not cost
        the turn. Same assembly rules as _call_stream: content joined, tool
        calls merged by index, reasoning dropped (the reply is the answer).
        """
        parts: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        finish = None
        for line in (text or "").splitlines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data or data == "[DONE]":
                continue
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            if ev.get("usage"):
                usage = ev["usage"]
            choice = (ev.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                parts.append(piece)
            for tc in delta.get("tool_calls") or []:
                i = int(tc.get("index") or 0)
                slot = calls.setdefault(
                    i, {"id": "", "type": "function",
                        "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
        content = "".join(parts)
        out_calls = [calls[i] for i in sorted(calls)]
        if not out_calls and _LEAK_MARK.search(content):
            content, out_calls = recover_leaked_calls(content)
        if is_void_text(content) and not out_calls:
            _e = _EmptyCompletion(f"{p.name} returned an empty completion")
            # this parser keeps the reasoning in its own list; what the
            # budget went to is what the sentence he reads needs
            _e.reasoning = "".join(
                str(x) for x in (locals().get("thoughts") or []))
            raise _e
        cb = getattr(self, "trace_cb", None)
        if cb:
            try:
                cb("sse_body_as_answer", provider=p.name, chunks=len(parts))
            except Exception:
                pass
        return {"content": content, "tool_calls": out_calls,
                "truncated": (finish == "length" and not out_calls),
                "usage": usage or {}}

    async def _call_stream(self, p: Provider, messages: list,
                           tools: list | None, max_tokens: int | None,
                           on_delta,
                           first_byte: asyncio.Event | None = None,
                           activity: list | None = None,
                           no_content_cap: float | None = None,
                           light: bool = False,
                           background: bool = False) -> dict:
        """SSE chat completions: the same request with stream=true, content
        chunks passed to on_delta as they land, the final message assembled
        and returned exactly as _call does."""
        messages = self._egress(messages)
        messages, tools = self._cacheable(p, messages, tools)
        body = {
            "model": self._model_of(p),
            "messages": messages,
            "max_tokens": max_tokens or p.max_tokens,
            "temperature": 0.4,
            "stream": True,
        }
        self._apply_reasoning(p, body)
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        parts: list[str] = []
        thoughts: list[str] = []
        t_think: list[float] = []       # first thinking chunk, first answer
        calls: dict[int, dict] = {}
        usage: dict = {}
        finish = ""
        n_chunks, dkeys, shapes = 0, {}, []
        async with self._client.stream(
                "POST", p.base_url.rstrip("/") + "/chat/completions",
                headers=p.auth_headers() | {"Content-Type": "application/json"},
                json=body,
                timeout=p.timeout) as r:
            if r.status_code == 200 and first_byte is not None \
                    and not first_byte.is_set():
                first_byte.set()          # TTFB: the hedge race reads this
            if r.status_code != 200:
                text = (await r.aread()).decode("utf-8", "replace")
                if r.status_code == 429:
                    # THE THIRD RAISE SITE (gate 7, 12-17): the body is in
                    # `text` right here, and this one raised without it, so a
                    # 429 on a streaming request still read "429 for 60s" while
                    # the same 429 on the JSON path carried the sentence.
                    _dw = _daily_cap_wait(text)
                    raise _RateLimited(p.name, retry_after=max(
                        _retry_after_secs(r), _dw),
                        message=_err_words(p, text), daily=_dw > 0)
                if r.status_code == 402:
                    raise _BillingError(f"{p.name} 402 payment/credits")
                if r.status_code in (401, 403):
                    txt = text.lower()
                    if "insufficient" in txt or "billing" in txt \
                            or "quota" in txt:
                        raise _BillingError(
                            f"{p.name} {r.status_code} quota/billing")
                    raise _AuthError(f"{p.name} {r.status_code}: bad API key")
                if r.status_code in (500, 502, 503, 504):
                    raise _ServerError(f"{p.name} {r.status_code}",
                               status=r.status_code,
                               retry_after=_retry_after_secs(r))
                if r.status_code == 400:
                    raise _classify_400(p.name, _err_body(p, text))
                if r.status_code in (404, 409, 413, 422):
                    # permanent: never this request on this provider
                    body = _err_body(p, text)
                    raise _RequestError(
                        f"{p.name} {r.status_code}: {body}",
                        r.status_code, body)
                raise _BadResponse(
                    f"{p.name} {r.status_code}: {_err_body(p, text)}")

            if "text/event-stream" not in r.headers.get(
                    "content-type", ""):
                # a provider that ignores stream=true answers one plain
                # JSON completion: treat its content as a single chunk.
                # No chunks flow, so the idle watchdog cannot judge it:
                # the whole-call cap alone governs this body.
                if activity is not None:
                    activity[0] = float("inf")
                try:
                    data = json.loads(await r.aread())
                    choice = (data.get("choices") or [{}])[0]
                    msg = choice.get("message") or {}
                except (ValueError, TypeError) as e:
                    raise _BadResponse(
                        f"{p.name} malformed: non-SSE body") from e
                piece = msg.get("content") or ""
                calls = msg.get("tool_calls") or []
                if piece:
                    try:
                        on_delta(piece)
                    except Exception:
                        pass      # a UI callback never kills a reply
                if not calls and _LEAK_MARK.search(piece):
                    piece, calls = recover_leaked_calls(piece)
                if not piece.strip() and not calls:
                    _e = _EmptyCompletion(
                        f"{p.name} returned an empty completion")
                    # what the budget went to, so the sentence he reads can
                    # say it (main 12-17)
                    _e.reasoning = "".join(thoughts)
                    raise _e
                cut = (choice.get("finish_reason") == "length"
                       and not calls)
                res = {"content": piece, "tool_calls": calls,
                       "truncated": cut, "usage": data.get("usage") or {}}
                rs = _reasoning_of(msg)
                if rs:
                    res["reasoning"] = rs
                cb = getattr(self, "trace_cb", None)
                if cb:
                    try:
                        cb("llm_stream_keys", provider=p.name, chunks=0,
                           message_keys=sorted(
                               k for k in msg if k.startswith("reasoning")),
                           include_reasoning=bool(
                               body.get("include_reasoning")),
                           thinking_chars=len(rs))
                    except Exception:
                        pass
                return res

            t_open = time.monotonic()
            n_content = 0
            async for line in r.aiter_lines():
                if activity is not None:
                    activity[0] = time.monotonic()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                if ev.get("usage"):
                    usage = ev["usage"]
                choice = (ev.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                n_chunks += 1
                if len(shapes) < 4:
                    sh = _reasoning_shape(delta)
                    if sh:
                        shapes.append(sh)
                for k in delta:
                    if k in ("reasoning", "reasoning_content",
                             "reasoning_details", "content", "tool_calls"):
                        dkeys[k] = dkeys.get(k, 0) + 1
                think = _reasoning_of(delta)
                if think:
                    if not t_think:
                        t_think.append(time.monotonic())
                    thoughts.append(think)
                    cb = FRONT_REASONING.get()
                    if cb:
                        try:
                            cb(think)
                        except Exception:
                            pass      # a UI callback never kills a reply
                piece_now = delta.get("content") or ""
                if isinstance(piece_now, str) and piece_now:
                    n_content += 1
                if no_content_cut(light=light, background=background,
                                  started=t_open, now=time.monotonic(),
                                  n_content=n_content, n_calls=len(calls),
                                  cap=no_content_cap):
                    # reasoning is not an answer: a stream that has produced
                    # neither a word nor a tool call by the cap is abandoned
                    # so the chain can try another key inside the turn
                    raise _NoContent(p.name, time.monotonic() - t_open,
                                     n_chunks)
                piece = delta.get("content")
                if piece:
                    if len(t_think) == 1:
                        t_think.append(time.monotonic())
                    parts.append(piece)
                    try:
                        on_delta(piece)
                    except Exception:
                        pass          # a UI callback never kills a reply
                for tc in delta.get("tool_calls") or []:
                    i = int(tc.get("index") or 0)
                    slot = calls.setdefault(
                        i, {"id": "", "type": "function",
                            "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += fn["arguments"]
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]

        cb = getattr(self, "trace_cb", None)
        if cb:
            try:        # keys and counts only, never content
                cb("llm_stream_keys", provider=p.name, chunks=n_chunks,
                   delta_keys=dkeys, shapes=shapes,
                   include_reasoning=bool(body.get("include_reasoning")),
                   effort=(body.get("reasoning") or {}).get("effort")
                   or body.get("reasoning_effort"),
                   front=FRONT_REASONING.get() is not None,
                   thinking_chars=sum(len(x) for x in thoughts))
            except Exception:
                pass
        content = "".join(parts)
        tool_calls = [calls[i] for i in sorted(calls)]
        if not tool_calls and _LEAK_MARK.search(content):
            content, tool_calls = recover_leaked_calls(content)
        if not content.strip() and not tool_calls:
            raise _EmptyCompletion(f"{p.name} returned an empty "
                                   "completion")
        cut = finish == "length" and not tool_calls
        res = {"content": content, "tool_calls": tool_calls,
               "truncated": cut, "usage": usage}
        if thoughts:
            res["reasoning"] = "".join(thoughts)[:REASONING_MAX]
            if t_think:
                res["reasoning_ms"] = int(1000 * (
                    (t_think[1] if len(t_think) > 1 else time.monotonic())
                    - t_think[0]))
        return res


REASONING_MAX = 8000


def _text_of(x) -> str:
    """Readable text out of a str, or a list/dict of text parts."""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return _text_of(x.get("text") or x.get("summary")
                        or x.get("content") or "")
    if isinstance(x, list):
        return "".join(_text_of(i) for i in x)
    return ""


def _reasoning_shape(obj) -> list:
    """Types, key names and lengths of an object's reasoning fields, never
    the content: for the debug trace."""
    out = []
    if not isinstance(obj, dict):
        return out
    for k in ("reasoning_content", "reasoning"):
        if k in obj:
            v = obj[k]
            out.append([k, type(v).__name__,
                        len(v) if isinstance(v, (str, list)) else 0])
    for d in obj.get("reasoning_details") or []:
        if isinstance(d, dict):
            out.append(["detail", d.get("type"),
                        {k: (len(v) if isinstance(v, (str, list)) else
                             type(v).__name__) for k, v in d.items()
                         if k != "type"}])
        else:
            out.append(["detail", type(d).__name__])
    return out


def _reasoning_of(obj) -> str:
    """Thinking text a provider returns next to the answer, if any."""
    if not isinstance(obj, dict):
        return ""
    t = _text_of(obj.get("reasoning_content")) or _text_of(
        obj.get("reasoning"))
    if not t.strip():
        # OpenRouter's structured form: a list of typed blocks. Plain text
        # and summary blocks are readable; encrypted ones are skipped.
        parts = []
        for d in obj.get("reasoning_details") or []:
            if isinstance(d, dict) and d.get("type") != "reasoning.encrypted":
                x = _text_of(d)
                if x:
                    parts.append(x)
        t = "".join(parts)
    return t[:REASONING_MAX] if t else ""


def _usage_of(out: dict, p) -> dict:
    u = out.get("usage") or {}
    used = int(u.get("total_tokens") or 0) or (
        int(u.get("prompt_tokens") or 0)
        + int(u.get("completion_tokens") or 0))
    if not used:
        return {}
    d = {"used": used, "prompt": int(u.get("prompt_tokens") or 0),
         "completion": int(u.get("completion_tokens") or 0),
         "provider": p.name}
    if getattr(p, "context", 0):
        d["limit"] = int(p.context)
    return d


_LEAK_MARK = re.compile(r"<\s*(?:tool_call|[^<>]*invoke\s+name=)", re.I)
_TC_BLOCK = re.compile(r"<tool_call>(.*?)</tool_call>", re.S | re.I)
_INVOKE = re.compile(
    r"<[^<>]*invoke\s+name=[\"']([^\"']+)[\"'][^<>]*>(.*?)"
    r"</[^<>]*invoke\s*>", re.S | re.I)
_PARAM = re.compile(
    r"<[^<>]*parameter\s+name=[\"']([^\"']+)[\"'][^<>]*>(.*?)"
    r"</[^<>]*parameter\s*>", re.S | re.I)
# stray wrapper tags left around invokes (DSML function_calls blocks)
_WRAP = re.compile(r"</?[^<>]*(?:function_calls|tool_calls)[^<>]*>", re.I)


def _mk_call(i: int, name: str, args) -> dict:
    return {"id": f"leak_{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def recover_leaked_calls(content: str) -> tuple[str, list]:
    """AJ: weak models print tool calls as markup in reply text. Parse
    them back into real calls; markup that cannot be parsed is stripped
    (surrounding text kept), so a leaked block never reaches the owner.
    Runs only when a marker is present."""
    calls: list = []

    def tc(m):
        try:
            d = json.loads(m.group(1).strip())
            name = d.get("name") or (d.get("function") or {}).get("name")
            args = d.get("arguments", d.get("parameters", {}))
            if isinstance(args, str):
                args = json.loads(args or "{}")
            if name and isinstance(args, dict):
                calls.append(_mk_call(len(calls), str(name), args))
        except (ValueError, AttributeError, TypeError):
            pass
        return ""

    def inv(m):
        args = {k: v.strip() for k, v in _PARAM.findall(m.group(2))}
        calls.append(_mk_call(len(calls), m.group(1), args))
        return ""

    out = _TC_BLOCK.sub(tc, content)
    out = _INVOKE.sub(inv, out)
    out = _WRAP.sub("", out)
    # an opened but never closed tool_call is cut, never delivered
    out = re.sub(r"<tool_call>.*$", "", out, flags=re.S | re.I)
    return out.strip(), calls


def _finite_secs(raw) -> float | None:
    """The header's number in seconds, or None when it cannot be a wait.

    A server may send `Retry-After: nan` or `Retry-After: inf`, and float()
    accepts both: nan because it is a float that compares false against
    everything, inf because it is a float that compares true. Neither is a
    wait a server can ask for. inf parks the task for the life of the process;
    nan becomes a NaN timer, which stops every timer in the process (the
    paragraph on finite_wait below says how). Every clamp in the tree passed
    nan through, because min(nan, 20) is nan and max(nan, 0.0) is nan - only
    the argument order decides, and one site had the lucky order and the other
    did not (main 12-16)."""
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def finite_wait(wait) -> float:
    """A delay that is safe to hand to asyncio, and why that is not automatic.

    asyncio.sleep(nan) does not raise: it is call_later(nan), and a handle
    whose when is NaN breaks the loop's heap, because a NaN compares false
    against everything. heapq's ordering stops being an ordering, _scheduled[0]
    stops being the earliest, _run_once computes max(0, nan - now) which is
    nan, and select() parks with no deadline while call_soon callbacks keep
    draining. The loop looks alive, every timer in the process stops, and a
    profiler sees an idle epoll with no Python frame - which is exactly the
    hang we chased for four deploys (main 12-16). An infinite delay is the
    quieter twin: the task is parked for the life of the process.

    Neither is ever a wait we meant, so a non-finite delay becomes 0.0, one
    pass round the loop, rather than a timer that exists with a broken when.
    The parsers refuse non-finite headers at the door; this is the second
    gate, for the next cause of the same shape - a division, a subtraction of
    two infinities, or a config field that reached arithmetic before it was
    validated."""
    try:
        w = float(wait)
    except (TypeError, ValueError):
        return 0.0
    if w != w or w in (float("inf"), float("-inf")):
        return 0.0
    return max(0.0, w)


def _retry_after_secs(r) -> float:
    """Parse Retry-After (seconds or HTTP-date) and quota-reset headers
    (x-ratelimit-reset-requests / x-ratelimit-reset, epoch or seconds)."""
    ra = r.headers.get("retry-after")
    if ra:
        secs = _finite_secs(ra)
        if secs is not None:
            return max(0.0, secs)
        try:                       # an HTTP-date, the other legal form
            from email.utils import parsedate_to_datetime
            return max(0.0, parsedate_to_datetime(ra).timestamp()
                       - time.time())
        except Exception:          # noqa: BLE001
            pass
    for k in ("x-ratelimit-reset-requests", "x-ratelimit-reset"):
        v = r.headers.get(k)
        if v:
            try:
                f = float(v)
                if f != f or f in (float("inf"), float("-inf")):
                    continue
                return max(0.0, f - time.time()) if f > 1e9 else max(0.0, f)
            except ValueError:
                pass
    return 0.0


def _daily_cap_wait(body: str) -> float:
    """Seconds until a daily-quota 429 resets (next UTC midnight), or 0
    when the 429 is per-minute/transient. OpenRouter's free pool signals
    its account-wide day cap with the slug free-models-per-day; a day-capped
    provider retried every turn just burns the chain, so it sits out until
    the reset.

    A NON-ZERO ANSWER IS THE CLASS TOO (#392, 12-21): only the day slug gets
    one, so each raise site passes `daily=_dw > 0` and the sentence never has
    to infer a day cap from how big the number happens to be. The number is
    the reset, and it is small in the last hour before UTC midnight - which is
    exactly why it could not be the class."""
    if "free-models-per-day" not in body:
        return 0.0
    midnight = (int(time.time() // 86400) + 1) * 86400
    return max(60.0, midnight - time.time())


class _BillingError(Exception):
    pass


class _AuthError(Exception):
    """A rejected key (401/403, not quota): dead for hours, never raw
    text to the owner."""


class _RateLimited(Exception):
    """A 429, with the provider's own words kept.

    It carried only the provider's name, so every sentence built from it said
    "429 for Ns" and the reason the provider gave was thrown away at the raise
    site where the body still existed (gate 3, 12-17: a 200 with
    "upstream rate limit exceeded" came out as "429 for 0s"). The other four
    classes carry their message; this one does now too, and the chain appends
    it to the reason.
    """

    def __init__(self, name, retry_after: float = 0, message: str = "",
                 daily: bool = False):
        self.retry_after = retry_after
        self.message = str(message or "")[:200]
        # THE CLASS THE PROVIDER NAMED (#392, 12-21): a 429 whose body carries
        # the day slug is a spent usage window, and that fact travels from the
        # raise site where the body still exists instead of being inferred
        # later from the length of the wait. It cannot be inferred: the number
        # _daily_cap_wait returns shrinks towards UTC midnight, so for one
        # hour a day a day cap looked like a short 429.
        self.daily = bool(daily)
        super().__init__(name)


class _ServerError(Exception):
    """A 5xx from the provider. It carries the status and the Retry-After it
    sent, because the vision path has to tell a 503 it may retry from a 413
    it must not, and the wait the server asked for is the number to wait."""

    def __init__(self, msg: str = "", status: int = 0, retry_after: float = 0.0):
        super().__init__(msg)
        self.status = int(status or 0)
        self.retry_after = float(retry_after or 0.0)


def _req_note(messages: list, e: Exception) -> str:
    """Failure detail for logs: the error plus the request's shape, so a
    malformed request is visible instead of a bare 'bad response'."""
    roles = {}
    size = 0
    for m in messages:
        roles[m.get("role", "?")] = roles.get(m.get("role", "?"), 0) + 1
        c = m.get("content")
        size += len(c) if isinstance(c, str) else 0
    role_txt = ",".join(f"{k}x{v}" for k, v in sorted(roles.items()))
    return (f"{type(e).__name__}: {str(e)[:100]} | "
            f"req {len(messages)} msgs ({role_txt}), ~{size}B")


_VOID = re.compile(
    r"^[\s`\"']*(?:json)?[\s`\"']*(?:\{\s*\}|\[\s*\]|null|undefined|[\(\[]\s*empty\s*[\)\]]|[\(\[]\s*no\s+(?:reply|response|output)\s*[\)\]])?"
    r"[\s`\"'.]*$", re.I)


def is_void_text(text) -> bool:
    """True for output that says nothing: empty, whitespace, or only an
    empty JSON value ({}, [], null) such as a model echoes after a tool
    returned nothing. Never shown to the owner as a reply."""
    return not isinstance(text, str) or bool(_VOID.match(text.strip()))


# a capped light call is raised to a floor that covers reasoning tokens,
# otherwise a reasoning model returns an empty completion
_REASONING_FLOOR = 1024
_CALL_GRACE = 30      # wall-clock grace over p.timeout for a whole call

# set only around the front chat's own streamed calls: the reasoning
# callback (batched, redacted by the agent) and the permission to apply the
# chat's reasoning level. Workers, delegates, heartbeat and dream never see
# either, whatever the task they were spawned from had set.
WORKER_PREF: contextvars.ContextVar = contextvars.ContextVar(
    "worker_pref", default=None)       # sub-agent model preference (name)
WORKER_MODEL: contextvars.ContextVar = contextvars.ContextVar(
    "worker_model", default=None)      # sub-agent model id on that entry
WORKER_LEVEL: contextvars.ContextVar = contextvars.ContextVar(
    "worker_level", default=None)      # sub-agent reasoning effort
FRONT_REASONING: contextvars.ContextVar = contextvars.ContextVar(
    "solus_front_reasoning", default=None)
# A wait this long says so before it is sat out (main 12-16): the park
# path speaks for a parked turn, and a retry that keeps the turn in hand
# owes him the same sentence instead of silence.
_WAIT_NOTE_AFTER = 2.5

LIGHT_TURN: contextvars.ContextVar = contextvars.ContextVar(
    "solus_light_turn", default=False)   # a simple-tier (light) chat call


class _NoContent(Exception):
    """A stream that reasoned past the cap without producing a word.

    Live 12-15 (twice, real NIM): 782 and 1616 reasoning chunks, zero content
    deltas, zero tool calls, over 60 seconds, then silence. The connection was
    healthy and the model was busy thinking; nothing was ever going to arrive
    inside the turn's budget. This is a reason to move to another key, not a
    sick provider.
    """

    def __init__(self, provider: str, waited: float, chunks: int):
        self.provider = provider
        self.waited = waited
        self.chunks = chunks
        super().__init__(
            f"{provider}: no content or tool call in {round(waited)}s "
            f"({chunks} chunks)")


def no_content_cut(*, light: bool, background: bool, started: float,
                   now: float, n_content: int, n_calls: int,
                   cap: float | None) -> bool:
    """Whether a stream with no content and no tool call has waited long
    enough to abandon.

    Counted on what the stream produced, not wall time alone: a model that is
    emitting content slowly is answering, and cutting it would lose work. Only
    a stream that has produced neither a content delta nor a tool call is
    indistinguishable from a hang.
    """
    if background or light or not cap or cap <= 0:
        return False
    if n_content or n_calls:
        return False
    return (now - started) >= cap


class _EmptyCompletion(Exception):
    """200 with an empty completion: the cap was spent on reasoning."""


class _BadResponse(Exception):
    pass


class _RequestError(_BadResponse):
    """A permanent 4xx: this request can never succeed on this provider
    (unknown model, unprocessable body, payload too large). Never retried
    on the same model and never cooled down - the provider is healthy,
    the request is not (idea: LiteLLM/nanobot NON_FALLBACK kinds)."""
    def __init__(self, msg: str, status: int = 0, body: str = ""):
        super().__init__(msg)
        self.status = status
        self.body = body


# A BARE "not found" IS NOT A STATEMENT ABOUT A MODEL (measured 12-16). The
# gateway answers an unknown model name with "404 page not found", that
# matched this marker, and the entry was benched a day and reported to him as
# "still rate-limited, back in about 1440 min" - a cause and a duration
# invented from a permanent error. The marker now needs the word model beside
# the phrase, so the retired-model cases it was written for still match and a
# generic page-not-found does not.
_RETIRED_MARK = re.compile(
    r"model[^.]{0,60}not found|not found[^.]{0,30}model|no such model"
    r"|retired|decommissioned"
    # OpenRouter's own words for a withdrawn model (tinsel-alpha, 12-09):
    # "no longer available on OpenRouter: no provider serves this model
    # anymore" / "No endpoints found for <model>"
    r"|no provider serves|no longer available|no endpoints found", re.I)
_CONTENT_LEN_MARK = re.compile(
    r"(token|length|context|window).*(exceed|reduce|too|maximum|limit)|"
    r"(exceed|reduce|too long|maximum|limit).*(token|length|context|window)",
    re.I)


def _err_body(p: Provider, text: str, limit: int = 200) -> str:
    """A provider's own error text with the credential scrubbed.

    Some providers echo the key they rejected ("invalid api key rc-..."),
    and this text reaches the app's status lines, the trace and the logs,
    so the entry's key is cut by exact value first, then the usual secret
    patterns run over what is left."""
    t = (text or "")[:limit]
    key = "" if p.keyless else p.api_key()
    if key:
        t = t.replace(key, "[key]")
    return _redact.redact(t)


_RETRY_IN_TEXT = re.compile(
    r"(?i)(?:retry|try again|wait)\D{0,20}(\d+(?:\.\d+)?)\s*(?:s|sec|second)?")


def _provider_error_200(p: Provider, data: dict):
    """The exception for a 200 whose body is the provider's own error.

    Measured 12-17 (the shape sweep): a provider that answers 200 with
    {"error": {"message": "upstream rate limit exceeded", "code": 429}} was
    classified "malformed: {...}", the chain counted a 5xx, benched the key for
    five minutes, and the turn said every model was rate-limited - by accident,
    for a reason the code never read. The body is the provider talking, so its
    words and its own code decide the class, and its message is what a reader
    gets instead of "malformed".
    """
    err = data.get("error")
    if isinstance(err, str):
        err = {"message": err}
    if not isinstance(err, dict):
        err = {}
    msg = str(err.get("message") or err.get("detail") or "")[:200]
    code = err.get("code")
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 0
    low = msg.lower()
    if code == 429 or "rate limit" in low or "rate-limit" in low \
            or "too many requests" in low:
        # THE FIFTH ROUTE CARRIES THE CLASS TOO (#392, 12-21): a 200 whose
        # body is the provider's own error can say "free-models-per-day" as
        # well, and this site classified it from the message and then threw
        # the class away - the same defect the four raise sites had, on a
        # route a 429-shaped search does not find. The wait is the day's
        # reset when the body names a day cap, so the sentence and the bench
        # agree; a body that names only a transient 429 keeps its own wait.
        _wait = _retry_after_secs_text(msg)
        _dw = _daily_cap_wait(msg)
        return _RateLimited(p.name, retry_after=max(_wait or 0, _dw),
                            message=msg, daily=_dw > 0)
    if code in (401, 403) or "api key" in low or "unauthor" in low \
            or "forbidden" in low:
        if "quota" in low or "billing" in low or "insufficient" in low:
            return _BillingError(f"{p.name} {code or 403}: {msg}")
        return _AuthError(f"{p.name} {code or 401}: {msg}")
    if "quota" in low or "billing" in low or "insufficient" in low:
        return _BillingError(f"{p.name}: {msg}")
    if code in (400, 404, 409, 413, 422) or "model" in low and "not" in low:
        return _RequestError(f"{p.name} {code or 400}: {msg}", code or 400, msg)
    return _ServerError(f"{p.name} 200 with an error body: {msg}",
                        status=200)


def _err_words(p: Provider, text: str) -> str:
    """The provider's own sentence from an error body, or "".

    A body that is not an error object is not a sentence: appending it to a
    reason puts raw JSON in front of a person ("429 for 0s: {"ok": true,
    "choices": ...}"), which is worse than the bare number it replaced.
    """
    try:
        data = json.loads(text or "")
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    err = data.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("detail") or "")[:200]
    if isinstance(err, str):
        return err[:200]
    return str(data.get("message") or data.get("detail") or "")[:200]


def _retry_after_secs_text(text: str) -> float | None:
    """The wait a provider wrote in its own words, if it wrote one."""
    m = _RETRY_IN_TEXT.search(text or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except (TypeError, ValueError):
        return None


def _foreign_envelope(data: dict):
    """A completion in another provider's shape, or None.

    A provider on the compatible path that answers in the native shape (a
    "content" list of text blocks and no "choices") is answering, and the
    answer is unambiguous. Read it rather than calling it malformed.
    """
    blocks = data.get("content")
    if not isinstance(blocks, list) or data.get("choices"):
        return None
    text = "".join(str(b.get("text") or "") for b in blocks
                   if isinstance(b, dict) and b.get("type") in (None, "text"))
    if not text.strip():
        return None
    return {"content": text, "tool_calls": [],
            "truncated": str(data.get("stop_reason") or "") == "max_tokens",
            "usage": data.get("usage") or {}}


def _classify_400(pname: str, text: str) -> Exception:
    """Split a 400: real context overflow vs a permanent request error
    (content_filter, invalid params). A 400 only maps to _ContextTooLong
    when the body actually talks about length."""
    txt = text.lower()
    if "content_filter" in txt or "content policy" in txt:
        return _RequestError(f"{pname} 400 content filter: {text[:200]}",
                             400, text[:200])
    if ("context" in txt and ("too long" in txt or "maximum" in txt)) \
            or _CONTENT_LEN_MARK.search(text):
        return _ContextTooLong(pname)
    return _RequestError(f"{pname} 400: {text[:200]}", 400, text[:200])


class _ContextTooLong(Exception):
    pass
