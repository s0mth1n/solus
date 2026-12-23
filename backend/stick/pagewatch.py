"""What a page watch reads, what it ignores, and what it says (row 42, 12-19).

The watch loop in agent.py fetches; this decides. Pure functions, no I/O, so
every rule here is testable on a string.

Three things a single hash of the page text could not do:

  noise     a clock, "5 minutes ago", "1,234 people are viewing this" and a
            copyright year change on their own and are not news. They are
            masked out of the fingerprint, so a page whose only change is its
            own clock stays quiet, while the line he cares about still fires
  a part    `focus` keeps only the lines around a phrase ("Rent"), `ignore`
            drops lines that hold a phrase ("Sponsored") - the plain-words
            version of changedetection.io's include/ignore filters
  a rule    "drops below 2000", "temperature above 35", '"Sold out"
            disappears' are read once from his words and judged on the page
            with no model call. Words the rule cannot read, or a page with
            two candidate numbers, still go to the light model: a guess at
            which price he meant is worse than asking

The fingerprint of a page with nothing volatile on it, and no focus or ignore,
is byte for byte the text the old build hashed (agent._page_text), so a watch
armed before this change does not refire on upgrade.
"""
from __future__ import annotations

import re

# block-level tags end a line; inline ones (span, a, b, td) do not, so a
# table row stays one line ("A2 5,999") and a label stays with its value
_BLOCK = re.compile(
    r"(?i)</?(?:p|div|li|ul|ol|tr|table|thead|tbody|h[1-6]|br|hr|section|"
    r"article|header|footer|nav|aside|main|dt|dd|dl|blockquote|pre|form|"
    r"option|title|figcaption)\b[^>]*>")

_MON = (r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?")
_DATE = (rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{2,4}}|"
         rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MON},?\s+\d{{4}}|"
         rf"{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|today|yesterday)")
_TIME = r"(?:\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?(?:\s*(?-i:[A-Z]{2,4})\b)?)"
_AGO = (r"(?:just now|a (?:few )?(?:seconds?|minutes?|moments?) ago|"
        r"an? (?:hour|day|week) ago|\d+\s*(?:s|secs?|seconds?|m|mins?|"
        r"minutes?|h|hrs?|hours?|d|days?|w|weeks?)\s+ago)")

# Each of these is a span that changes by itself on a page nobody edited.
# A bare date or a bare "14:05" is NOT here: "the concert moved to 5 Jan"
# and "departs 14:05" are news. A date counts as noise only behind a word
# that says it is the page's own stamp ("updated", "as of"...), or with
# seconds on it, which no human-edited schedule carries.
_NOISE = re.compile("|".join([
    rf"\b(?:last\s+)?(?:updated|refreshed|generated|fetched|retrieved|"
    rf"checked|modified|as of|current time|server time|page loaded|"
    rf"published|posted)\b\s*(?:on|at)?\s*:?\s*"
    rf"(?:{_DATE}(?:\s*(?:at|,)?\s*{_TIME})?|{_TIME}|{_AGO})",
    rf"{_AGO}",
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?",
    r"\b\d{1,2}:\d{2}:\d{2}(?:\.\d+)?(?:\s*[ap]\.?m\.?)?",
    r"\b\d[\d,.]*\s*[km]?\+?\s+(?:people|users|visitors|viewers|"
    r"shoppers|others|customers)?\s*(?:are\s+|is\s+)?(?:viewing|watching|"
    r"online|looking at this|bought (?:this )?(?:in the )?(?:past|last) "
    r"\w+|visitors?|views?|page ?views|hits|reads|plays)\b",
    r"\b(?:views?|visitors?|page ?views|hits|viewers|reads)\s*[:=]\s*"
    r"\d[\d,.]*\s*[km]?",
    r"(?:\u00a9|\(c\)|copyright)\s*\d{4}(?:\s*[-\u2013]\s*\d{4})?",
]), re.I)

IGNORE_MAX = 600      # stored characters of ignore phrases
FOCUS_MAX = 120       # stored characters of the focus phrase
TEXT_MAX = 20000      # stored characters of the last text (as before)


def mask(text: str) -> str:
    """The text with every self-changing span replaced by one marker."""
    return _NOISE.sub("\u2026", text or "")


def lines(body: str) -> list[str]:
    """Visible text of a page, one line per block. Joined with spaces this is
    exactly agent._page_text(body): the same scripts and styles dropped, the
    same tags removed, only the line breaks kept."""
    text = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", body or "")
    text = _BLOCK.sub("\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return [" ".join(x.split()) for x in text.split("\n") if x.strip()]


def phrases(raw, cap: int = IGNORE_MAX) -> list[str]:
    """'Sponsored; Ad' or ['Sponsored', 'Ad'] -> ['sponsored', 'ad'],
    bounded so a long list cannot grow the row."""
    if isinstance(raw, (list, tuple)):
        raw = ";".join(str(x) for x in raw)
    out, used = [], 0
    for p in re.split(r"[;\n]", str(raw or "")):
        p = " ".join(p.split())[:80].lower()
        if p and p not in out and used + len(p) + 1 <= cap:
            out.append(p)
            used += len(p) + 1
    return out


def view(body: str, ignore=(), focus: str = "") -> list[str]:
    """The lines a watch compares: the focused part, minus ignored lines.

    Focus keeps each line holding the phrase and the line after it, because
    a label and its value are often two blocks ("Rent" / "30,000 per
    month"). No match is an empty view, which the caller reads as "the part
    you watch is gone" rather than as the whole page."""
    got = lines(body)
    f = (focus or "").strip().lower()
    if f:
        keep = set()
        for i, ln in enumerate(got):
            if f in ln.lower():
                keep.update((i, i + 1))
        got = [ln for i, ln in enumerate(got) if i in keep]
    ign = [p for p in ignore if p]
    if ign:
        got = [ln for ln in got if not any(p in ln.lower() for p in ign)]
    return got


def fingerprint(text: str) -> str:
    """What the hash is taken over: the masked text, whitespace collapsed,
    so a line break is never a change and an old one-line baseline compares
    equal to the same page read as lines."""
    return " ".join(mask(" ".join((text or "").split())).split())


_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def _units(text: str) -> list[str]:
    return [x.strip() for x in _SENTENCE.split(text or "") if x.strip()]


def _q(x: str) -> str:
    x = " ".join(x.split())
    return '"' + (x[:90] + "..." if len(x) > 90 else x) + '"'


def diff(old: str, new: str, limit: int = 2) -> str:
    """What changed, compared on masked lines and quoted from the real ones.

    A line whose only difference is a clock is not a change, so it is never
    quoted. One line out and one line in that differ only in their numbers
    is one change, said as "was ... now ...". Empty when nothing but noise
    moved."""
    a, b = _units(old), _units(new)
    ka, kb = {mask(x) for x in a}, {mask(x) for x in b}
    added = [x for x in b if mask(x) not in ka]
    gone = [x for x in a if mask(x) not in kb]
    if not added and not gone:
        return "" if fingerprint(old) == fingerprint(new) else \
            "the text was rewritten"
    skel = re.compile(r"\d[\d,.]*")
    bits, shown, total = [], 0, len(added) + len(gone)
    if added and gone and skel.sub("#", mask(added[0])) == skel.sub(
            "#", mask(gone[0])):
        bits.append(f"{_q(gone[0])} is now {_q(added[0])}")
        added, gone, shown = added[1:], gone[1:], 2
    for verb, side in (("now says ", added), ("no longer says ", gone)):
        if side and len(bits) < limit:
            bits.append(verb + _q(side[0]))
            shown += 1
    rest = total - shown
    said = "; ".join(bits)
    if rest > 0:
        said += f" (and {rest} more line{'s' if rest > 1 else ''})"
    return said


# ---- conditions from his words ----

_CUR = r"(?:\u20b9|\brs\.?|\binr\b|\$|\busd\b|\u20ac|\beur\b|\u00a3|\bgbp\b)"
_NUM = r"\d[\d,]*(?:\.\d+)?"
_OPS = [
    ("<=", r"at most|no more than|or less|or lower|(?:drops?|falls?|goes?|"
           r"comes? down) to|<="),
    (">=", r"at least|no less than|or more|or higher|reach(?:es)?|hits?|"
           r"(?:rises?|goes?|climbs?) to|>="),
    ("<", r"(?:drops?|falls?|goes?|dips?|comes? down) (?:below|under)|"
          r"below|under|less than|lower than|cheaper than|<"),
    (">", r"(?:rises?|goes?|climbs?|jumps?) (?:above|over|past)|above|"
          r"over|more than|higher than|greater than|exceeds?|>"),
]
# A subject is a word that names a measure on the page ("price 4999",
# "temperature 31"). A product name is not one: the first number after
# "iPhone" is the model, not the price, so "iphone under 60k" falls back to
# the currency-marked number instead.
_MEASURES = {"price", "cost", "rent", "fee", "fare", "temperature", "temp",
             "rating", "score", "rank", "speed", "rate", "salary", "bid",
             "total", "humidity", "aqi", "count", "stock", "level", "value",
             "mrp", "deposit", "emi", "premium", "odd", "yield", "weight"}
_GONE = (r"(?:disappears?|goes away|is gone|is removed|gets removed|"
         r"vanishes|is no longer (?:there|shown|listed|on the page))")
_COME = (r"(?:appears?|shows up|is (?:there|shown|listed|back|up)|comes back|"
         r"is added|gets added)")
_SAYS = r"(?:says?|shows?|contains?|mentions?|lists?|reads?)"


def _phrase(raw: str) -> str:
    raw = re.sub(r"(?i)^(?:.*?\b(?:when|if|once)\s+)", "", raw.strip())
    raw = re.sub(r"(?i)^(?:the\s+)?(?:text|words?|phrase|page\s+\w+)\s+", "",
                 raw)
    return raw.strip(" \"'\u201c\u201d\u2018\u2019.,")


def rule(cond: str) -> dict | None:
    """His condition as a rule this module can judge, or None.

    {"kind": "num", "op": "<", "limit": 2000.0, "subject": "price"|""} or
    {"kind": "text", "want": True|False, "text": "sold out"}."""
    c = " ".join((cond or "").split())
    if not c:
        return None
    m = (re.search(rf"(?i)\bno longer {_SAYS}\s+(.+)$", c)
         or re.search(rf"(?i)\b(?:does not|doesn'?t|stops?) "
                      rf"(?:{_SAYS}|saying|showing)\s+(.+)$", c))
    if m and _phrase(m.group(1)):
        return {"kind": "text", "want": False, "text": _phrase(m.group(1))}
    m = re.search(rf"(?i)^(.+?)\s+{_GONE}\s*[.!]?$", c)
    if m and _phrase(m.group(1)):
        return {"kind": "text", "want": False, "text": _phrase(m.group(1))}
    m = re.search(rf"(?i)^(.+?)\s+{_COME}\s*[.!]?$", c)
    if m and _phrase(m.group(1)) and not re.search(_NUM, m.group(1)):
        return {"kind": "text", "want": True, "text": _phrase(m.group(1))}
    m = re.search(rf"(?i)\b(?:page|site|it)\s+{_SAYS}\s+(.+)$", c)
    if m and _phrase(m.group(1)):
        return {"kind": "text", "want": True, "text": _phrase(m.group(1))}
    for op, words in _OPS:
        m = re.search(rf"(?i)^(.*?)(?<![a-z])(?:{words})(?![a-z])\s*"
                      rf"{_CUR}?\s*({_NUM})\s*(k\b)?", c)
        if not m:
            continue
        try:
            limit = float(m.group(2).replace(",", ""))
        except ValueError:
            return None
        if m.group(3):
            limit *= 1000
        before = re.findall(r"[a-z]+", m.group(1).lower())
        subject = next((w for w in reversed(before)
                        if w.rstrip("s") in _MEASURES), "")
        return {"kind": "num", "op": op, "limit": limit, "subject": subject}
    return None


def describe(r: dict) -> str:
    if r["kind"] == "text":
        return (f'"{r["text"]}" ' + ("appears" if r["want"] else
                                     "disappears"))
    lim = r["limit"]
    lim = int(lim) if lim == int(lim) else lim
    return f"{r['subject'] or 'the price'} {r['op']} {lim}"


def _numbers(text: str, subject: str) -> list[str]:
    """The candidate numbers on the page for this rule, as written."""
    if subject:
        stem = re.escape(subject.rstrip("s"))
        out = []
        for m in re.finditer(rf"(?i)\b{stem}s?\b", text):
            n = re.search(rf"{_NUM}", text[m.end():m.end() + 40])
            if n:
                out.append(n.group(0))
        return out
    pat = (rf"(?i){_CUR}\s*({_NUM})|({_NUM})\s*(?:rupees|rs\b|inr\b|usd\b|"
           rf"dollars|eur\b|euros|pounds)")
    return [m.group(1) or m.group(2) for m in re.finditer(pat, text)]


def judge(r: dict, text: str) -> dict | None:
    """{"met", "value", "evidence"} judged on the page, or None when the
    page does not settle it by rule (no number, or more than one)."""
    if r["kind"] == "text":
        here = r["text"].lower() in " ".join((text or "").split()).lower()
        return {"met": here == r["want"],
                "value": "present" if here else "absent", "evidence": ""}
    found = _numbers(mask(text or ""), r["subject"])
    vals = {}
    for raw in found:
        try:
            vals.setdefault(float(raw.replace(",", "")), raw)
        except ValueError:
            continue
    if len(vals) != 1:
        return None
    (num, raw), = vals.items()
    lim, op = r["limit"], r["op"]
    met = {"<": num < lim, "<=": num <= lim, ">": num > lim,
           ">=": num >= lim}[op]
    return {"met": met, "value": raw, "evidence": ""}
