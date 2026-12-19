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
(1.5 million, 2bn, 120k, 3 crore); and a number spelled as a word beside a
unit ("two days", "thirty days", "twenty-five percent"), read as the value it
spells so "2 days" and "two days" are one figure and "two days" is not
"thirty days".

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
    # A DATE WITH NO YEAR (12-19): "03/03" against a page saying "3 March" was
    # refused, because the slash form above requires a year and no figure was
    # read at all. Both orders are kept, the same either-order rule the full
    # slash form uses, so a match on either one carries the claim.
    ("dm", re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")),
)

# "1/2 cup" is a fraction, not a date: a bare d/m followed by a measure word is
# not read as a date. Bounded on purpose - the alternative is every fraction in
# a recipe becoming the second of March.
_FRACTION_AFTER = re.compile(
    r"^\s*(?:cups?|tsp|tbsp|teaspoons?|tablespoons?|oz|ounces?|lb|lbs|pounds?|"
    r"grams?|g|kg|ml|litres?|liters?|miles?|km|metres?|meters?|inches?|ft|feet|"
    r"hours?|minutes?|seconds?|percent)\b", re.I)

# a number as written: groups of three may be separated by , . or a space
# (1,299 / 1.299 / 1 299), and a decimal may follow either separator
_NUM = re.compile(r"(?<![\w.,])"
                  r"([+-]?(?:\d{1,2}(?:,\d{2})+,\d{3}"
                  r"|\d{1,3}(?:[.,\u00a0\u202f]\d{3})+"
                  r"|\d+)(?:[.,]\d+)?)")

# "Rs" MUST STAND ALONE (12-19): the alternative was bare `Rs\.?` under re.I,
# so it matched the tail of any word ending in "rs" - dollars, hours, years -
# and "for 4 hours 100" made 100 a rupee figure. A word boundary on both sides
# is what makes it a currency rather than the end of an ordinary word.
_BEFORE = re.compile(
    r"(?:R\$|US\$|A\$|C\$|S\$|HK\$|NZ\$|(?<![A-Za-z])Rs\.?(?![A-Za-z])|"
    r"[$€£₹¥₩₽₺₴฿]|"
    r"\b(usd|eur|gbp|inr|jpy|cny|rub|krw|try|brl|aud|cad|sgd|hkd|nzd|"
    r"chf|sek|nok|dkk|zar|aed|sar|mxn|php|idr|myr|thb|vnd|pln|czk|ils|"
    r"egp|ngn|kes|bdt|pkr|lkr|npr|uah))\s*$", re.I)
# A CURRENCY NAMED IN A LONGER FORM (12-19): "pounds sterling" was read as
# the figure "pounds" plus a leftover word "sterling" the page had to carry, so
# a true sentence was refused against a page saying "pounds". The qualifier is
# part of the currency now, the way the country word in "US dollars" already is.
_AFTER_CUR = re.compile(
    r"^\s*(?:(us|canadian|australian|singapore|hong\s+kong|new\s+zealand|"
    r"indian|british)\s+)?"
    r"(dollars?|rupees?|euros?|pounds?|yen|yuan|won|rubles?|roubles?|"
    r"francs?|dirhams?|riyals?|pesos?|ringgit|baht|dong|zloty|shekels?)\b"
    r"(?:\s+(sterling))?",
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
    unit: str = ""                    # a counted unit, canonical: day, year...


# ---- a number spelled as a word (12-19) -----------------------------------
# WHY: "within two days" and "within 2 days" are one figure, and a page saying
# "thirty days" states neither. Before this, the same number was two different
# numbers depending on how it was written - the word rule caught sixty against
# ninety by accident (neither is a stop word) and missed one/two/three
# entirely (they are), so a claim spelling a figure was refused for a page that
# wrote it in digits and a claim writing digits was refused for a page that
# spelled it. A spelled number beside a unit is read here as the figure it
# spells, with the same value and unit a digit gets, so both directions
# compare. A spelled number with NO unit beside it is left alone: "one of the
# files" is not a quantity anyone is asserting.
_NUM_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SPELL_MAG = {"hundred": 100, "thousand": 1000, "million": 10 ** 6,
              "billion": 10 ** 9}
_TOK = (r"(?:" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True)) + r"|"
        + "|".join(sorted(_SPELL_MAG, key=len, reverse=True))
        + r"|and(?=\s+(?:"
        + "|".join(sorted(list(_NUM_WORDS) + list(_SPELL_MAG),
                         key=len, reverse=True)) + r")))")
_SPELLED = re.compile(r"\b(" + _TOK + r"(?:[\s-]+" + _TOK + r")*)\b", re.I)
# the units a spelled or written number can be counted in. A unit makes the
# number a quantity ("two days"), and it is part of the figure: 2 days is not
# 2 weeks. Currency words and percent are read by the same code as digits.
_COUNT_UNITS = {
    "day": "day", "days": "day", "week": "week", "weeks": "week",
    "month": "month", "months": "month", "year": "year", "years": "year",
    "hour": "hour", "hours": "hour", "minute": "minute",
    "minutes": "minute", "night": "night", "nights": "night",
    "person": "person", "people": "person", "item": "item",
    "items": "item", "time": "time", "times": "time", "page": "page",
    "pages": "page", "user": "user", "users": "user",
    "employee": "employee", "employees": "employee", "staff": "staff",
    "guest": "guest", "guests": "guest", "seat": "seat",
    "seats": "seat", "copy": "copy", "copies": "copy", "unit": "unit",
    "units": "unit", "visit": "visit", "visits": "visit",
    "parcel": "parcel", "parcels": "parcel", "file": "file",
    "files": "file", "passage": "passage", "passages": "passage",
}
_COUNT_AFTER = re.compile(
    r"^\s*-?\s*(" + "|".join(sorted(_COUNT_UNITS, key=len, reverse=True))
    + r")\b", re.I)


def _count_unit_after(s: str, at: int):
    """(the canonical unit, where it ends) for a number at `at`, or (None, at).

    "2 days" and "2-day" are the same unit; the canonical form is singular so
    the plural spelling is not a second unit."""
    m = _COUNT_AFTER.match(s[at:at + 24])
    if not m:
        return None, at
    return _COUNT_UNITS[m.group(1).lower()], at + m.end()


def _spelled_value(phrase: str):
    """The number a spelled phrase states, or None.

    "twenty-five" is 25, "one hundred and twenty" is 120, "two million" is
    2000000. Bounded on purpose: a phrase that is not a number gives None
    rather than a guess."""
    total, current, saw, saw_num = 0, 0, False, False
    for w in re.split(r"[\s-]+", str(phrase or "").lower()):
        if not w or w == "and":
            continue
        if w in _NUM_WORDS:
            current += _NUM_WORDS[w]
            saw = saw_num = True
        elif w in _SPELL_MAG:
            if _SPELL_MAG[w] == 100:
                current = (current or 1) * 100
            else:
                total += (current or 1) * _SPELL_MAG[w]
                current = 0
            saw = True
        else:
            return None
    # a bare magnitude is not a number: "million users" in "1.5 million
    # users" is the digit figure's own magnitude, already read above
    return Decimal(total + current) if saw and saw_num else None


def _spelled_figures(s: str, spans: list, out: list) -> None:
    """A spelled number with a unit beside it, as a figure.

    The unit is what makes it a figure, and the unit is kept: "two days" is
    2 in days, so it is the same figure as "2 days" and a different figure
    from "two weeks" or "thirty days"."""
    for m in _SPELLED.finditer(s):
        if _overlaps(m.span(), spans):
            continue
        value = _spelled_value(m.group(1))
        if value is None:
            continue
        end = m.end()
        rest = s[end:end + 24]
        pct = _AFTER_PCT.match(rest)
        code = _AFTER_CODE.match(rest)
        cur = _AFTER_CUR.match(rest)
        unit, unit_end = _count_unit_after(s, end)
        if pct:
            kind, codes, stop = "pct", frozenset(), end + pct.end()
        elif code:
            kind, codes, stop = "cur", frozenset({code.group(1).lower()}), \
                end + code.end()
        elif cur:
            word = cur.group(2).lower().rstrip("s")
            pin = (cur.group(1) or "").lower().replace("  ", " ")
            kind = "cur"
            codes = frozenset(_WORD_PIN.get(pin) or _WORD.get(word) or ())
            stop = end + cur.end()
        elif unit:
            kind, codes, stop = "num", frozenset(), unit_end
        else:
            # no unit beside it: not a quantity, and the word rule owns it
            continue
        spans.append(m.span())
        # the figure as it was written, unit and all, so a refusal names it
        # the way the page does ("two days", not "two")
        fig = Figure(text=" ".join(s[m.start():stop].split()), kind=kind,
                     value=value, codes=codes, span=m.span(), unit=unit or "")
        out.append(fig)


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
            elif kind == "dm":                      # no year: either order
                a, b = int(g[0]), int(g[1])
                if _FRACTION_AFTER.match(s[m.end():m.end() + 20]):
                    continue
                cand = []
                if 1 <= a <= 31 and 1 <= b <= 12:
                    cand.append((None, b, a))       # 19/12
                if 1 <= b <= 31 and 1 <= a <= 12:
                    cand.append((None, a, b))       # 12/19
                dates = tuple(dict.fromkeys(cand))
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
        # a count unit is part of the figure, the same way a currency is:
        # "2 days" is 2 in days, so it is not the figure "2 weeks"
        stop = after[2] if after else end
        if kind is None:
            cu, cu_end = _count_unit_after(s, stop)
            if cu:
                fig.unit = cu
                stop = cu_end
        # the figure as it was written, unit and all, so a refusal can name
        # it the way the page does ("1299 dollars", not "1299")
        tail = s[end:stop]
        head = s[pre:start] if pre < start else ""
        fig.text = " ".join((head + raw + tail).split()) or raw
        out.append(fig)
    # a spelled number beside a unit is the same figure as its digits, in
    # both directions ("two days" = "2 days")
    _spelled_figures(s, spans, out)
    # in the order they were written, whichever reader found them, so the
    # range rule below pairs neighbours that really are neighbours
    out.sort(key=lambda f: f.span[0])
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
    # a unit is part of the figure: 2 days is not 2 weeks. When either side
    # wrote no unit, the value is all there is to compare, which is the same
    # rule that lets a spec table's bare "1299" satisfy "1299 dollars".
    if claim.unit and src.unit and claim.unit != src.unit:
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


# The units that measure a span of time, so a refusal about "2 weeks" can
# name the page's "two days" without also naming its prices or its dates.
_TIME_UNITS = frozenset({"second", "seconds", "sec", "secs", "s",
                         "minute", "minutes", "min", "mins",
                         "hour", "hours", "hr", "hrs",
                         "day", "days", "week", "weeks", "wk", "wks",
                         "fortnight", "fortnights",
                         "month", "months", "year", "years"})


def nearest(fig: Figure, src_figs) -> Figure | None:
    """The source figure closest to this one, to name in a refusal.

    THE SAME KIND OF FIGURE (12-19): the same kind AND the same unit, so a
    date is answered with the page's dates and "2 days" with the page's
    durations. A page with nothing of that kind gives None, and a refusal
    then says nothing about figures rather than pointing him at an unrelated
    number - "does not carry 03 (it says two days)" sent him to check the
    engineer's visit for a claim about the boiler's service date."""
    # A DURATION IS A DURATION IN ANY UNIT (12-19): "within 2 weeks" against a
    # page that says "two days" is a claim about the page's own duration, so
    # the refusal has to name "two days". Weeks and days are one family; a
    # date is not, and neither is money.
    pool = [g for g in src_figs
            if g.kind == fig.kind
            and (g.unit == fig.unit
                 or (fig.unit in _TIME_UNITS and g.unit in _TIME_UNITS))]
    if not pool:
        return None
    if fig.kind == "date" or fig.value is None:
        return pool[0]
    return min(pool, key=lambda g: abs((g.value or 0) - fig.value))
