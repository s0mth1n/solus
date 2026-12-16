"""Rolling-summary guards, in code (the small free model drifts):

- PROMPT keeps names, numbers, dates, codes and ids word for word, and
  forbids plans: promises live only in the commitments ledger.
- enforce_verbatim puts back any code or number the model dropped.
- strip_plans removes next-step / to-do lines a summarizer invented.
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
