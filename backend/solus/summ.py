"""Rolling-summary guards, in code (the small free model drifts):

- PROMPT keeps names, numbers, dates, codes and ids word for word, and
  forbids plans: promises live only in the commitments ledger.
- enforce_verbatim puts back any code or number the model dropped.
- strip_plans removes next-step / to-do lines a summarizer invented.

THE RANGE IS THE MECHANISM. A summary line records the id of the last
message it folded (store.chat_summary -> "upto"), and that range is what
makes the detail behind a summary reachable again (REOPEN_*, render_hits,
render_expanded). It is also the bound: the tool can only reach what
compaction actually replaced, because past that id the model already holds
the message verbatim. That property - not a prompt asking it to be careful -
is what stops paging detail back from becoming a way around compaction, and
every other limit here (6 messages, 1200 characters each, 4800 in all, 8
search hits with 120-character snippets) only makes it expensive enough to be
a decision. A summary that keeps no id range has lost its way back: nothing
below can find the originals, however well they are stored.
"""

from __future__ import annotations

import re

PROMPT = (
    "Update the running summary of a long chat between an owner and his "
    "agent. Keep every name, number, date, code and ID exactly verbatim, "
    "word for word. Keep decisions, preferences and what was done. Write "
    "only what actually happened in the messages. Do not add next steps, "
    "to-dos, plans or pending items; do not guess. Plain text, no "
    "markdown, under 250 words.\n"
    # HIS UNCERTAINTY IS PART OF WHAT HE SAID (measured 12-16: a fold turned
    # "i think mom's flight might be friday, not sure yet" into "Mom's
    # flight is Friday 6pm", a maybe into a fact). A summary that drops a
    # hedge is not shorter, it is wrong.
    "Keep his uncertainty: if he said might, maybe, I think, probably, "
    "perhaps or not sure, the claim keeps that word and is not written as "
    "fact. Keep a negation attached to what it forbids (do not book the "
    "6am one) and a condition attached to what it qualifies (only if it is "
    "under 4000), rather than folding either into the fact.\n"
    # the same shape compact.py already asks a worker's summary for, so the
    # two summaries of one conversation agree about how doubt is written
    "End with one line: Unverified: every claim not confirmed by a "
    "message, as \"UNVERIFIED: <claim> - <basis>\", or None.")

_TOKEN = re.compile(r"(?<![\w])(?=[\w\-./:@]*\d)[\w\-./:@]{4,40}(?![\w])")
_PLAN_HEAD = re.compile(
    r"^\s*[-*]?\s*(?:next steps?|to-?dos?|action items?|open items?|"
    r"pending(?: items?| tasks?| asks?)?|follow-?ups?|plans?)\s*[:\-]",
    re.I)
_PLAN_MID = re.compile(
    r"\b(?:next steps?|to-?dos?|action items?|open items?|pending "
    r"(?:items?|tasks?|asks?))\s*[:\-][^.\n]*\.?", re.I)


def keep_tokens(text: str, limit: int = 40) -> list:
    """Digit-bearing tokens (codes, ids, dates, amounts), in order."""
    from .tools import looks_secret
    seen, out = set(), []
    for m in _TOKEN.finditer(text or ""):
        t = m.group(0).strip(".,:;")
        if len(t) < 4 or t in seen or looks_secret(t):
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= limit:
            break
    return out


def enforce_verbatim(new: str, sources: list, cap: int = 12) -> str:
    """Append a line with any source token the new summary lost."""
    have = new or ""
    missing = []
    for src in sources:
        for t in keep_tokens(src):
            if t not in have and t not in missing:
                missing.append(t)
    if not missing:
        return have
    return have.rstrip() + "\nKept exactly: " + ", ".join(missing[-cap:])


_UNVERIFIED_HEAD = re.compile(r"^\s*(?:#{1,6}\s*)?unverified\s*[:\-]\s*", re.I)


def normalise_unverified(text: str) -> str:
    """One spelling for the doubt line.

    The prompt names it twice - "End with one line: Unverified:" and the
    shape "UNVERIFIED: <claim> - <basis>" - and a model may follow either,
    so the fold and the worker's compaction could write the same line in two
    cases and neither would recognise the other's. Anything that reads or
    compares these lines needs one spelling, so it is fixed on the way in."""
    out = []
    for ln in str(text or "").splitlines():
        m = _UNVERIFIED_HEAD.match(ln)
        if m:
            ln = "UNVERIFIED: " + ln[m.end():]
        out.append(ln)
    return "\n".join(out)


_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")
_NUMBERISH = re.compile(r"[A-Za-z0-9][A-Za-z0-9:./\-]*\d[A-Za-z0-9:./\-]*")
_NOT_CONTENT = {"i", "he", "she", "the", "unverified", "none", "ok",
                "understood", "noted"}


def invented_names(summary: str, sources: list, limit: int = 8) -> list:
    """An invented-name-and-number warning, NOT a faithfulness check.

    Names and numbers in the summary that appear nowhere in the messages it
    summarised. Measured on seven scripted summaries: it catches an invented
    weekday ("Saturday" for "friday") and an invented amount ("5000" for
    "4000"), and it cannot see a hedge collapsed into a fact, a negation
    dropped, a condition turned into a claim, or two facts merged - because
    every word of those is a word the messages already contain. Token
    presence is not meaning, so this must never be sold as one. It is worth
    having because an invented date or number is the most damaging single
    failure and the cheapest to catch."""
    corpus = " ".join(str(s or "") for s in sources).lower()
    words = set(re.findall(r"[a-z0-9']+", corpus))
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n", str(summary or "")):
        if not sentence.strip():
            continue
        toks = set()
        for w in _WORD.findall(sentence):
            if w[0].isupper() and w.lower() not in _NOT_CONTENT:
                toks.add(w.lower())
        for w in _NUMBERISH.findall(sentence):
            toks.add(w.lower())
        for t in sorted(toks):
            if t not in words and t not in corpus and t not in out:
                out.append(t)
                if len(out) >= limit:
                    return out
    return out


def strip_plans(text: str) -> str:
    out = []
    for ln in (text or "").splitlines():
        if _PLAN_HEAD.match(ln):
            continue
        ln = _PLAN_MID.sub("", ln).rstrip()
        out.append(ln)
    return "\n".join(out).strip()


# ---- the detail behind the summary (row 1) ---------------------------------
#
# PORTED DESIGN, NOT PORTED CODE. picoclaw keeps the messages a summary
# replaced in its own store and hands the model two tools to page them back:
# pkg/seahorse/short_retrieval.go::(*RetrievalEngine).Grep and
# ::ExpandMessages, pkg/seahorse/tool_grep.go::GrepTool and tool_expand.go,
# registered at pkg/agent/context_seahorse.go (RegisterTool calls). picoclaw
# is Go, MIT, Copyright (c) 2026 PicoClaw contributors; this is Python, so what
# is taken is the shape - a summary line that keeps an id range, a search that
# returns ids and snippets, an expand that returns the originals by id - and
# none of its source.
#
# THE BOUND IS PART OF THE MECHANISM, NOT A LIMIT ON IT. A tool that hands
# back the whole compacted region in one call makes the summary pointless:
# the cheapest way to answer anything becomes "page it all back", and the
# model stops paying for compaction while still paying for the tokens. So one
# expand returns at most REOPEN_MAX_IDS messages, each cut at
# REOPEN_MAX_CHARS, at most REOPEN_TOTAL_CHARS in all; one search returns at
# most REOPEN_MAX_HITS ids with REOPEN_SNIPPET-character snippets and no full
# text. Recovering a 300-message compacted region therefore costs about fifty
# calls, which is a decision the model has to make each time rather than
# something that happens by default.
REOPEN_MAX_IDS = 6
REOPEN_MAX_CHARS = 1200
REOPEN_TOTAL_CHARS = 4800
REOPEN_MAX_HITS = 8
REOPEN_SNIPPET = 120


def _flat(text) -> str:
    return " ".join(str(text or "").split())


def snippet(text, words, width: int = REOPEN_SNIPPET) -> str:
    """A window of the stored message around the earliest word it matched.

    The window is cut out of the stored text and never built from the query,
    so a snippet is always something he actually wrote."""
    flat = _flat(text)
    low, at = flat.lower(), -1
    for w in words or []:
        i = low.find(str(w).lower())
        if i >= 0 and (at < 0 or i < at):
            at = i
    if at < 0:
        at = 0
    start = max(0, at - width // 3)
    piece = flat[start:start + width]
    return (("..." if start else "") + piece
            + ("..." if start + width < len(flat) else ""))


def clip(text, cap: int = REOPEN_MAX_CHARS) -> tuple:
    """The stored text up to `cap` characters, and how many were cut.

    The cut is said in the result: a message that stops mid-sentence with no
    marker reads as the whole of what he said."""
    s = str(text or "")
    if len(s) <= cap:
        return s, 0
    return s[:cap], len(s) - cap


def render_hits(rows, words, total: int, upto: int) -> str:
    """What a search behind the summary hands back: ids, roles, snippets.

    A search that matched nothing says so and returns nothing. There is no
    fallback to the nearest message: something plausible where the truth is
    "no match" is the failure this whole row is about."""
    q = " ".join(str(w) for w in words or [])
    if not rows:
        return (f"no message behind the summary matches {q!r}. Nothing was "
                "returned.")
    lines = [f"{len(rows)} of {int(total)} message(s) behind the summary "
             f"match (it covers #1-#{int(upto)}), newest first:"]
    for r in rows:
        lines.append(f"#{int(r['id'])} {r['role']}: "
                     f"{snippet(r['content'], words)}")
    if int(total) > len(rows):
        lines.append("The rest are older: ask for narrower words to reach "
                     "them.")
    lines.append("history_detail op=expand ids=[...] returns one word for "
                 "word.")
    return "\n".join(lines)


def _when(ts) -> str:
    try:
        from . import dates as _ds
        return _ds.owner_str(float(ts), "%Y-%m-%d %H:%M")
    except Exception:
        return ""


def render_expanded(rows, missing, not_behind, upto: int) -> str:
    """The stored messages themselves, word for word, and what was not
    returned. Every id asked for is answered by name, so a miss is a miss."""
    out, used = [], 0
    for i, r in enumerate(rows):
        body, cut = clip(r["content"])
        if out and used + len(body) > REOPEN_TOTAL_CHARS:
            out.append(f"{len(rows) - i} more message(s) were not returned: "
                       f"one call carries at most {REOPEN_TOTAL_CHARS} "
                       "characters. Ask again for the rest.")
            break
        used += len(body)
        when = _when(r.get("ts"))
        head = f"#{int(r['id'])} ({r['role']}" + (f", {when}" if when else "") + "):"
        out.append(head + "\n" + body
                   + (f"\n[cut {cut} characters; the message is longer]"
                      if cut else ""))
    for rid in not_behind:
        out.append(f"#{rid}: not behind the summary (it covers "
                   f"#1-#{int(upto)}). Nothing was returned for it.")
    for rid in missing:
        out.append(f"#{rid}: no such message in this chat's history.")
    return "\n\n".join(out) if out else "nothing was asked for"
