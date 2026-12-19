"""The numbers in a sentence, so a figure is compared as a value.

WHY (12-19): docanswer.words() keeps letters only, so a claim and the page
under it were compared on their words alone. "the Pixel 9 costs 1299
dollars" and "The Pixel 9 costs 799 dollars" reduce to the same word set
{pixel, costs, dollars}: the claim was grounded by a page stating a
different price, flagged as resting on one source, and never refused. A
figure is its own axis now, compared by value and unit rather than by
spelling, so "$1,299", "USD 1299" and "1,299 dollars" are one figure and
1299 against 799 is a mismatch.

Shapes read: currency by symbol ($ EUR etc, Rs), by code (USD, INR, ...) or by
word (dollars, rupees, ...); thousands separators in the US (1,299,999),
Indian (12,99,999) and European (1.299,50) forms; a range as two figures
("$1,299-$1,499", "799 to 899"); a percentage (12%, 12.5 percent); a date
(December 19, 2026 / 19 Dec 2026 / 2026-12-19 / 12/19/2026); a magnitude
(1.5 million, 2bn, 120k, 3 crore).

What it does not do: it does not know whether a number means the same thing
in two places, only that the value and the unit agree. So "17" in "iOS 17"
is not satisfied by a page saying "17.1", and "40" is not satisfied by
"40.5". That strictness is deliberate: the fuzz that would let 17.1 pass 17
is the same fuzz that lets 1299 pass 799.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)")
_MONTH_NO = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
             "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}

# a currency symbol, and the codes it may stand for ($ is not one currency)
_SYM = {
    "$": ("usd", "cad", "aud", "nzd", "sgd", "hkd", "mxn"),
    "\u20ac": ("eur",), "\u00a3": ("gbp",), "\u20b9": ("inr",),
    "\u00a5": ("jpy", "cny"), "\u20a9": ("krw",), "\u20bd": ("rub",),
    "\u20ba": ("try",), "\u20b4": ("uah",), "\u0e3f": ("thb",),
}
_SYM_PREFIX = {"us$": "usd", "a$": "aud", "c$": "cad", "s$": "sgd",
               "hk$": "hkd", "nz$": "nzd", "r$": "brl"}
_CODE = frozenset("""
usd eur gbp inr jpy cny rub krw try brl aud cad sgd hkd nzd chf sek nok dkk
zar aed sar mxn php idr myr thb vnd pln czk ils egp ngn kes bdt pkr lkr npr
uah
""".split())
# a currency word, and the codes it may stand for
_WORD = {
    "dollar": ("usd", "cad", "aud", "nzd", "sgd", "hkd", "mxn"),
    "rupee": ("inr",), "euro": ("eur",), "pound": ("gbp",), "yen": ("jpy",),
    "yuan": ("cny",), "won": ("krw",), "ruble": ("rub",), "rouble": ("rub",),
    "franc": ("chf",), "dirham": ("aed",), "riyal": ("sar",),
    "peso": ("mxn",), "ringgit": ("myr",), "baht": ("thb",),
    "dong": ("vnd",), "zloty": ("pln",), "shekel": ("ils",),
}
# "US dollars", "canadian dollars": the country word pins the code
_WORD_PIN = {"us": ("usd",), "american": ("usd",), "canadian": ("cad",),
             "australian": ("aud",), "singapore": ("sgd",),
             "hong kong": ("hkd",), "new zealand": ("nzd",),
             "indian": ("inr",), "british": ("gbp",)}
# the words that spell a figure's unit rather than say anything about it.
# A claim writing "12.5 percent" and a page writing "12.5%" state one figure
# in two notations, so the page is not required to carry "percent" as a word.
UNIT_WORDS = frozenset("""
percent per cent pct percnt dollar dollars rupee rupees euro euros pound
pounds yen yuan won ruble rubles rouble roubles franc francs dirham dirhams
riyal riyals peso pesos ringgit baht dong zloty shekel shekels hundred
thousand k mn million m bn billion b trillion lakh lakhs crore crores
usd eur gbp inr jpy cny rub krw try brl aud cad sgd hkd nzd chf sek nok
dkk zar aed sar mxn php idr myr thb vnd pln czk ils egp ngn kes bdt pkr
lkr npr uah rs
us american canadian australian singapore hong kong zealand indian british
january february march april june july august september october november
december jan feb mar apr jun jul aug sep sept oct nov dec
""".split())
_MAG = {"hundred": 100, "thousand": 1000, "k": 1000, "mn": 10 ** 6,
        "million": 10 ** 6, "m": 10 ** 6, "bn": 10 ** 9, "billion": 10 ** 9,
        "b": 10 ** 9, "trillion": 10 ** 12, "lakh": 10 ** 5,
        "lakhs": 10 ** 5, "crore": 10 ** 7, "crores": 10 ** 7}

_DATE_PATS = (
    ("iso", re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")),
    ("mdy", re.compile(_MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
                       r"(?:\s*,?\s*(\d{4}))?(?!\d)", re.I)),
    ("dmy", re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?"
                       + _MON + r"\.?(?:\s*,?\s*(\d{4}))?(?!\d)", re.I)),
    ("my", re.compile(_MON + r"\.?\s+(\d{4})(?!\d)", re.I)),
    ("slash", re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{2,4})(?!\d)")),
)

# a number as written: groups of three may be separated by , . or a space
# (1,299 / 1.299 / 1 299), and a decimal may follow either separator
_NUM = re.compile(r"(?<![\w.,])"
                  r"([+-]?(?:\d{1,2}(?:,\d{2})+,\d{3}"
                  r"|\d{1,3}(?:[.,\u00a0\u202f]\d{3})+"
                  r"|\d+)(?:[.,]\d+)?)")

_BEFORE = re.compile(
    r"(?:R\$|US\$|A\$|C\$|S\$|HK\$|NZ\$|Rs\.?|"
    r"[$€£₹¥₩₽₺₴฿]|"
    r"\b(usd|eur|gbp|inr|jpy|cny|rub|krw|try|brl|aud|cad|sgd|hkd|nzd|"
    r"chf|sek|nok|dkk|zar|aed|sar|mxn|php|idr|myr|thb|vnd|pln|czk|ils|"
    r"egp|ngn|kes|bdt|pkr|lkr|npr|uah))\s*$", re.I)
_AFTER_CUR = re.compile(
    r"^\s*(?:(us|canadian|australian|singapore|hong\s+kong|new\s+zealand|"
    r"indian|british)\s+)?"
    r"(dollars?|rupees?|euros?|pounds?|yen|yuan|won|rubles?|roubles?|"
    r"francs?|dirhams?|riyals?|pesos?|ringgit|baht|dong|zloty|shekels?)\b",
    re.I)
_AFTER_CODE = re.compile(
    r"^\s*\b(usd|eur|gbp|inr|jpy|cny|rub|krw|try|brl|aud|cad|sgd|hkd|"
    r"nzd|chf|sek|nok|dkk|zar|aed|sar|mxn|php|idr|myr|thb|vnd|pln|czk|"
    r"ils|egp|ngn|kes|bdt|pkr|lkr|npr|uah)\b", re.I)
_AFTER_PCT = re.compile(r"^\s*(%|percent\b|per\s+cent\b|pct\b|percnt\b)", re.I)
_AFTER_MAG = re.compile(r"^\s*(%s)\b" % "|".join(sorted(_MAG, key=len,
                                                       reverse=True)), re.I)


@dataclass
class Figure:
    """One figure as a value, with the unit it was written with."""
    text: str
    kind: str = "num"                 # num | cur | pct | date
    value: object = None              # Decimal, or None for a date
    codes: frozenset = frozenset()    # acceptable currency codes
    dates: tuple = ()                 # ((y|None, m|None, d|None), ...)
    span: tuple = (0, 0)              # where it was written in the text


def _dec(tok: str):
    """A written number as a Decimal, with its separators read."""
    t = (str(tok).strip().replace("\u00a0", "").replace("\u202f", "")
         .replace("'", "").replace("_", ""))
    neg = t.startswith("-")
    t = t.lstrip("+-")
    if not t:
        return None
    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):          # 1.299,50
            t = t.replace(".", "").replace(",", ".")
        else:                                    # 1,299.50
            t = t.replace(",", "")
    elif "," in t or "." in t:
        sep = "," if "," in t else "."
        parts = t.split(sep)
        head = parts[0]
        if len(parts) > 2:
            if sep == "," or all(len(x) == 3 for x in parts[1:]):
                t = "".join(parts)               # 1,234,567 / 12,99,999
            else:
                t = "".join(parts)
        elif sep == "," and len(parts[1]) == 3 and 1 <= len(head) <= 3 \
                and head != "0":
            t = "".join(parts)                   # 1,299 is grouping
        elif sep == "." and len(parts[1]) == 3 and 1 <= len(head) <= 3 \
                and parts[1] == "000":
            t = "".join(parts)                   # 1.000 is grouping
        else:
            t = head + "." + parts[1]            # 12.5 / 0,5 / 1.299
    try:
        d = Decimal(t)
    except (InvalidOperation, ValueError):
        return None
    return -d if neg else d


def _codes_before(s: str, at: int):
    """(codes, where the symbol or code starts) for a number at `at`."""
    m = _BEFORE.search(s[max(0, at - 14):at])
    if not m:
        return None, at
    tok = m.group(0).strip()
    low = tok.lower()
    start = max(0, at - 14) + m.start(0)
    if low.startswith("rs"):
        return frozenset({"inr"}), start
    if low in _SYM_PREFIX:
        return frozenset({_SYM_PREFIX[low]}), start
    if low in _SYM:
        return frozenset(_SYM[low]), start
    for sym, codes in _SYM.items():
        if tok.endswith(sym):
            return frozenset(codes), start
    if m.group(1) and m.group(1).lower() in _CODE:
        return frozenset({m.group(1).lower()}), start
    return None, at


def _unit_after(s: str, at: int):
    """("cur", codes) | ("pct", ()) | ("mag", mult) | None, and the end."""
    rest = s[at:at + 24]
    m = _AFTER_PCT.match(rest)
    if m:
        return ("pct", (), at + m.end())
    m = _AFTER_CODE.match(rest)
    if m:
        return ("cur", frozenset({m.group(1).lower()}), at + m.end())
    m = _AFTER_CUR.match(rest)
    if m:
        word = m.group(2).lower().rstrip("s")
        pin = (m.group(1) or "").lower().replace("  ", " ")
        codes = _WORD_PIN.get(pin) or _WORD.get(word) or ()
        return ("cur", frozenset(codes), at + m.end())
    m = _AFTER_MAG.match(rest)
    if m:
        word = m.group(1).lower()
        # a bare "m" or "b" is metres or a letter unless it is written onto
        # the number: "1.5m" is a magnitude, "5 m" is not
        if word in ("m", "b") and at > 0 and s[at - 1].isspace():
            return None
        return ("mag", _MAG[word], at + m.end())
    return None


def _overlaps(span, spans) -> bool:
    a, b = span
    for c, d in spans:
        if a < d and c < b:
            return True
    return False


def _date_figures(s: str, spans: list, out: list) -> None:
    for kind, rx in _DATE_PATS:
        for m in rx.finditer(s):
            if _overlaps(m.span(), spans):
                continue
            g = m.groups()
            dates = ()
            if kind == "iso":
                y, mo, d = int(g[0]), int(g[1]), int(g[2])
                if 1 <= mo <= 12 and 1 <= d <= 31:
                    dates = ((y, mo, d),)
            elif kind == "mdy":
                mo = _MONTH_NO[g[0][:3].lower()]
                d = int(g[1])
                y = int(g[2]) if g[2] else None
                if 1 <= d <= 31:
                    dates = ((y, mo, d),)
            elif kind == "dmy":
                d = int(g[0])
                mo = _MONTH_NO[g[1][:3].lower()]
                y = int(g[2]) if g[2] else None
                if 1 <= d <= 31:
                    dates = ((y, mo, d),)
            elif kind == "my":
                mo = _MONTH_NO[g[0][:3].lower()]
                dates = ((int(g[1]), mo, None),)
            else:                                   # slash: either order
                a, b = int(g[0]), int(g[1])
                y = int(g[2])
                if y < 100:
                    y += 2000 if y < 70 else 1900
                cand = []
                if 1 <= a <= 31 and 1 <= b <= 12:
                    cand.append((y, b, a))          # 19/12/2026
                if 1 <= b <= 31 and 1 <= a <= 12:
                    cand.append((y, a, b))          # 12/19/2026
                dates = tuple(dict.fromkeys(cand))
            if not dates:
                continue
            spans.append(m.span())
            out.append(Figure(text=m.group(0).strip(), kind="date",
                              dates=dates, span=m.span()))


def figures(text) -> list:
    """Every figure in the text, in order, each as a value and a unit."""
    s = str(text or "")
    out: list = []
    spans: list = []
    _date_figures(s, spans, out)
    for m in _NUM.finditer(s):
        if _overlaps(m.span(), spans):
            continue
        raw = m.group(1)
        val = _dec(raw)
        if val is None:
            continue
        start, end = m.span(1)
        fig = Figure(text=raw, span=(start, end))
        codes, pre = _codes_before(s, start)
        after = _unit_after(s, end)
        kind, unit, mult = None, frozenset(), 1
        if after and after[0] == "pct":
            kind = "pct"
        elif after and after[0] == "cur":
            kind, unit = "cur", after[1]
        elif after and after[0] == "mag":
            mult = after[1]
        if kind is None and codes:
            kind, unit = "cur", codes
        if after and after[0] == "cur":
            # "$1.2bn": the magnitude follows the currency word or code
            m2 = _AFTER_MAG.match(s[after[2]:after[2] + 12])
            if m2 and not (m2.group(1).lower() in ("m", "b")
                           and s[after[2] - 1].isspace()):
                mult = _MAG[m2.group(1).lower()]
        fig.kind = kind or "num"
        fig.value = val * mult
        fig.codes = unit
        # the figure as it was written, unit and all, so a refusal can name
        # it the way the page does ("1299 dollars", not "1299")
        tail = s[end:after[2]] if after else ""
        head = s[pre:start] if pre < start else ""
        fig.text = " ".join((head + raw + tail).split()) or raw
        out.append(fig)
    # a range's endpoints share one unit: "$1,299-1,499" is two dollar
    # figures, and "1,299-1,499 dollars" is two dollars figures as well
    for i in range(1, len(out)):
        a, b = out[i - 1], out[i]
        gap = s[a.span[1]:b.span[0]]
        if not re.fullmatch(r"\s*(?:-|\u2013|\u2014|to|and|through|~)\s*",
                            gap or ""):
            continue
        if b.kind == "num" and a.kind == "cur":
            b.kind, b.codes = "cur", a.codes
        elif a.kind == "num" and b.kind == "cur":
            a.kind, a.codes = "cur", b.codes
    return out



def _date_pair(claim, src) -> bool:
    cy, cm, cd = claim
    sy, sm, sd = src
    if cm is None or sm is None or cm != sm:
        return False
    if cd is not None and sd is not None and cd != sd:
        return False
    if cd is not None and sd is None:
        return False
    if cy is not None and sy is not None and cy != sy:
        return False
    return True


def same(claim: Figure, src: Figure) -> bool:
    """Does the source state the claim's figure, in any notation?"""
    if claim.kind == "date" or src.kind == "date":
        return claim.kind == src.kind == "date" and any(
            _date_pair(c, s) for c in claim.dates for s in src.dates)
    if claim.value is None or src.value is None:
        return False
    if claim.value != src.value:
        return False
    if claim.kind == "num":
        return True                      # the claim named no unit
    if src.kind == "num":
        # a spec table writes "Price: 1299", so a page that states the bare
        # number does state the claim's figure; the unit is the claim's
        # reading of it. Two different units are still a mismatch below.
        return True
    if claim.kind != src.kind:
        return False                     # 12% is not 12 dollars
    if claim.kind == "pct":
        return True
    if claim.codes and src.codes:
        return bool(claim.codes & src.codes)
    return True


def missing(claim_figs, src_figs) -> list:
    """The claim's figures the source does not state."""
    return [c for c in claim_figs if not any(same(c, s) for s in src_figs)]


def nearest(fig: Figure, src_figs) -> Figure | None:
    """The source figure closest to this one, to name in a refusal."""
    pool = [g for g in src_figs if g.kind == fig.kind]
    if not pool:
        return None
    if fig.kind == "date" or fig.value is None:
        return pool[0]
    return min(pool, key=lambda g: abs((g.value or 0) - fig.value))
