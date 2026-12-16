"""A photo of a receipt, an invoice or a bill: the numbers, read, not guessed.

The model reads the pixels - it is the only thing here that can see - and
this module does everything that must not depend on a model's arithmetic:

- the figures come back as they are printed, as strings, never as numbers
  this code reformatted: "1.234,56" stays "1.234,56" whatever his locale is
- a figure the reading was not sure of is marked unread, and a total above
  an unread line is not presented as certain
- the printed total is checked against the lines: a total that does not add
  up says so rather than being reported as verified
- what could not be read at all (a smudge, a crop, a fold, a language the
  reading did not recognise) is named in the report

The reading is asked for as JSON so the fields are separate, but nothing in
that JSON is trusted as a number: every figure is parsed here, in the
receipt's own decimal convention, and compared with Decimal.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

# THE CURRENCY INSTRUCTION IS MEASURED, AND IT EARNS ITS TOKENS (12-16).
# Ten runs of one photograph that prints "Rs. 500.00", arms in separate
# checkouts, counting what the model returns BEFORE any normalisation:
#   old instruction ("ISO code if printed, else the symbol exactly as
#   printed"):        currency an ISO code 0 of 10; a symbol left in the
#                     total 7 of 10; one answer unusable
#   this instruction: currency an ISO code 10 of 10; a symbol left in the
#                     total 10 of 10; every answer usable
# So it does the one job it was written for - the currency field - and it does
# NOT stop the symbol turning up in the total, which is why money_of() stays:
# the code cleans the figure, the instruction only names the money.

_ASK = (
    "Read this receipt, invoice or bill and answer with JSON only, no prose. "
    "Use these keys: vendor (string), date (string as printed), currency "
    "(the ISO code the bill prints, or the code its symbol stands for - Rs. "
    "and the rupee sign are INR; never the symbol and never a figure), total "
    "(string, exactly as printed), lines (array of objects with label "
    "(string), amount (string exactly as printed), confident (true or "
    "false)), unread (array of strings: every part of the image you could "
    "not read, and why - smudge, crop, fold, glare, or a language you do not "
    "recognise), notes (array of strings). Copy every figure character for "
    "character: if it is printed 1.234,56 write \"1.234,56\", and never "
    "convert it to another convention. If you cannot read a figure with "
    "confidence, still give your best characters but set confident to false "
    "and name it in unread. If the image is not a receipt at all, return "
    "{\"not_a_receipt\": true, \"why\": \"...\"}.")


@dataclass
class Line:
    label: str
    amount: str
    confident: bool = True


@dataclass
class Receipt:
    vendor: str = ""
    date: str = ""
    total: str = ""
    currency: str = ""
    lines: list = field(default_factory=list)
    unread: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    not_a_receipt: str = ""
    # a vision failure is the shared line's business, not this lane's verdict
    # (12-16): when it is set, this IS the reply, verbatim
    bare: str = ""
    # filled by check()
    adds_up: str = ""            # yes | no | cannot
    difference: str = ""
    sum_printed: str = ""

    def unread_lines(self) -> list:
        return [ln for ln in self.lines if not ln.confident]

    def certain(self) -> bool:
        return (bool(self.total) and not self.unread_lines()
                and self.adds_up != "no")


def _dec(text: str, style: str) -> Decimal | None:
    """One printed figure as a Decimal, in the receipt's own convention."""
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"[^\d,.\-]", "", s)
    if not s or not re.search(r"\d", s):
        return None
    if style == "eu":
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


# WHAT A BILL CALLS ITS MONEY (12-16): an Indian bill prints "Rs.", "Rs" or
# the rupee sign, and the reader hands that back where a currency code was
# asked for. Live: "Rs." landed in the currency column and "Rs. 415.00" in
# the amount column, so the row claimed a currency called "Rs." and its
# figure could not be parsed - the total was then "not checkable" for a
# receipt that plainly said 415.00. A token is turned into the code it
# stands for, and the figure keeps only its digits and separators.
_CUR_TOKENS = (
    ("₹", "INR"),
    (r"(?i)(?<![A-Za-z])rs\.?(?![A-Za-z])", "INR"),
    (r"(?i)(?<![A-Za-z])inr(?![A-Za-z])", "INR"),
    (r"(?i)(?<![A-Za-z])rupees?(?![A-Za-z])", "INR"),
    (r"\$", "USD"),
    (r"(?i)(?<![A-Za-z])usd(?![A-Za-z])", "USD"),
    ("€", "EUR"),
    (r"(?i)(?<![A-Za-z])eur(?![A-Za-z])", "EUR"),
    ("£", "GBP"),
    (r"(?i)(?<![A-Za-z])gbp(?![A-Za-z])", "GBP"),
)


def money_of(text) -> tuple:
    """(the figure with its currency marks taken off, the code they stand
    for or ""). "Rs. 1,800.00" -> ("1,800.00", "INR"); "500.00 Rs." ->
    ("500.00", "INR"); "1.234,56 EUR" -> ("1.234,56", "EUR"). The figure is
    never converted: only the money's name is taken off it."""
    s = str(text or "")
    code = ""
    for pat, cur in _CUR_TOKENS:
        if re.search(pat, s):
            code = code or cur
            s = re.sub(pat, " ", s)
    s = s.replace("/-", " ")          # "500.00/-" is a whole-rupee figure
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s, code


def currency_code(text) -> str:
    """The code a currency field stands for, or "" when it names none.

    "Rs." and the rupee sign are INR, "INR" is INR, "$" is USD. A field
    holding a figure or a stray word is not a currency and gives "" - a
    currency is never invented from what is left over."""
    s = str(text or "").strip()
    if not s:
        return ""
    _figure, code = money_of(s)
    if code:
        return code
    letters = re.sub(r"[^A-Za-z]", "", s)
    return letters.upper() if 2 <= len(letters) <= 4 else ""


def decimal_style(*figures: str) -> str:
    """How this receipt writes decimals: "1.234,56" is eu, "1,234.56" us.

    Read from the figures themselves, so a receipt printed in his own
    locale's opposite convention is summed correctly and shown untouched."""
    for f in figures:
        s = str(f or "")
        if "," in s and "." in s:
            return "eu" if s.rindex(",") > s.rindex(".") else "us"
        if "," in s and re.search(r",\d{1,2}$", s):
            return "eu"
    return "us"


def parse(reading) -> Receipt:
    """The model's JSON reading as a Receipt, with every figure a string."""
    if isinstance(reading, str):
        body = reading.strip()
        body = re.sub(r"(?is)^```(?:json)?\s*|\s*```$", "", body).strip()
        m = re.search(r"(?s)\{.*\}", body)
        try:
            data = json.loads(m.group(0) if m else body)
        except Exception:                                  # noqa: BLE001
            return Receipt(not_a_receipt=_NOT_JSON)
    else:
        data = reading or {}
    if not isinstance(data, dict):
        return Receipt(not_a_receipt="the reading was not an object")
    if data.get("not_a_receipt"):
        return Receipt(not_a_receipt=str(data.get("why")
                                         or "it is not a receipt"))
    total, total_code = money_of(data.get("total"))
    rec = Receipt(
        vendor=str(data.get("vendor") or "").strip(),
        date=str(data.get("date") or "").strip(),
        total=total,
        currency=(currency_code(data.get("currency")) or total_code),
        unread=[str(u) for u in (data.get("unread") or []) if str(u).strip()],
        # the note this app puts in its own prompt comes back in the reading
        # now and then; it is our words, not the receipt's
        notes=[str(n) for n in (data.get("notes") or [])
               if str(n).strip() and "ocr-grade" not in str(n).lower()])
    for ln in data.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        amount, line_code = money_of(ln.get("amount"))
        if not rec.currency and line_code:
            # the money's name was printed beside a line and nowhere else
            rec.currency = line_code
        rec.lines.append(Line(str(ln.get("label") or "").strip(), amount,
                              bool(ln.get("confident", True))))
    return rec


def check(rec: Receipt) -> Receipt:
    """Does the printed total add up from the lines that were read?

    Three answers, kept apart: yes, no (with the difference), and cannot -
    because a line is unread, and a sum over a guess is not a check."""
    style = decimal_style(rec.total, *[ln.amount for ln in rec.lines])
    total = _dec(rec.total, style)
    if total is None:
        rec.adds_up = "cannot"
        return rec
    if rec.unread_lines():
        rec.adds_up = "cannot"
        return rec
    got = Decimal("0")
    for ln in rec.lines:
        v = _dec(ln.amount, style)
        if v is None:
            rec.adds_up = "cannot"
            return rec
        got += v
    diff = got - total
    if abs(diff) < Decimal("0.01"):
        rec.adds_up = "yes"
        return rec
    rec.adds_up = "no"

    def _fmt(d: Decimal) -> str:
        out = f"{d:.2f}"
        return out.replace(".", ",") if style == "eu" else out

    rec.sum_printed = _fmt(got)
    rec.difference = ("-" if diff < 0 else "") + _fmt(abs(diff))
    return rec


def report(rec: Receipt) -> str:
    """The receipt as he reads it: the fields, the lines, and what is not
    certain. Figures are printed exactly as they were read."""
    if rec.bare:
        return rec.bare
    if rec.not_a_receipt:
        return ("I could not read this as a receipt: " + rec.not_a_receipt
                + ". Nothing was guessed.")
    cur = rec.currency
    out = []
    vendor = rec.vendor or "(vendor not read)"
    out.append(f"Vendor: {vendor}")
    out.append(f"Date: {rec.date or '(not read)'}")
    out.append(f"Total: {rec.total or '(not read)'}"
               + (f" {cur}" if cur else
                  (" (no currency printed)" if rec.total else "")))
    if rec.lines:
        out.append("Lines read from the image:")
        for ln in rec.lines:
            mark = "" if ln.confident else "  [unread - my best reading]"
            out.append(f"- {ln.label or '(no label)'}: {ln.amount or '?'}"
                       + (f" {cur}" if cur else "") + mark)
    # the arithmetic, said plainly and never as a verification it is not
    if rec.adds_up == "yes":
        out.append("The lines add up to the printed total.")
    elif rec.adds_up == "no":
        short = (rec.difference or "").startswith("-")
        out.append(f"The lines do not add up to the printed total: they come "
                   f"to {rec.sum_printed} against {rec.total}"
                   + (f" {cur}" if cur else "")
                   + f", a difference of {rec.difference.lstrip('-')} "
                   + ("short of it" if short else "over it")
                   + ". The printed total is what the receipt says, not "
                     "something I checked.")
    elif rec.unread_lines():
        out.append("I cannot check the total: one of the lines is unread, so "
                   "the printed total is what the receipt says, not a sum I "
                   "verified.")
    else:
        out.append("I cannot check the total: it has no lines I could read "
                   "under it, so it is what the receipt says, not a sum I "
                   "verified.")
    if not rec.certain():
        out.append("Treat the total as read, not confirmed.")
    if rec.unread:
        out.append("What I could not read: " + "; ".join(rec.unread) + ".")
    if rec.notes:
        out.append("Also: " + "; ".join(rec.notes) + ".")
    out.append("Every figure above is copied as it was printed, in the "
               "receipt's own convention.")
    return "\n".join(out)


# ---------------------------------------------------------------- reading

async def _see(app, data: bytes) -> str:
    """One vision call: the image and the ask, the raw answer back."""
    from . import vision
    img = vision.read(data)
    kept, _left = vision.fit([img])
    # vision.parts takes (images, text, left_out): the fourth argument here
    # was a TypeError on every receipt read until 12-16, and the lane
    # reported it as "the image could not be read (TypeError)"
    parts = vision.parts(kept, _ASK, 0)
    res = await app.llm.chat([{"role": "user", "content": parts}],
                             max_tokens=900, needs_vision=True,
                             task="receipt")
    return str((res or {}).get("content") or "")


_NOT_JSON = ("the reading did not come back as JSON, so there is nothing "
             "to check")


async def read_bytes(app, data: bytes) -> Receipt:
    """The receipt in an image: read, then checked, never inferred."""
    from .llm import NoVisionProvider, VisionUnavailable
    try:
        raw = await _see(app, data)
    except VisionUnavailable:
        # the reader failed on a photo that was fine: the shared line, not
        # this lane's verdict - and never a Python exception name at him
        return Receipt(bare=app._vision_failed_line())
    except NoVisionProvider:
        return Receipt(bare=("I can't read images on this setup, so I can't "
                             "read that receipt. Paste the text and I'll work "
                             "from it."))
    except Exception as e:                                 # noqa: BLE001
        return Receipt(not_a_receipt=f"the image could not be read "
                                     f"({type(e).__name__})")
    if not str(raw).strip():
        return Receipt(not_a_receipt="the reading came back empty")
    rec = check(parse(raw))
    if rec.not_a_receipt == _NOT_JSON:
        # PROSE IS NOT A READING, AND ONE MORE ASK IS CHEAP (12-16): live,
        # two photos in a five-photo run came back as prose and were lost as
        # unread, though the same photo read fine on another ask. The call
        # itself succeeded, so nothing else retries it. One more ask, and a
        # second prose answer is the end - never a loop.
        try:
            app.trace("receipt_json_retry")
        except Exception:                                  # noqa: BLE001
            pass
        again = await _see(app, data)
        if str(again or "").strip():
            rec2 = check(parse(again))
            if not rec2.not_a_receipt:
                return rec2
    return rec


# ------------------------------------------------------------ the expense
#
# A receipt he photographed is a line he can use. Several of them become one
# sheet, in date order, with a total - and a row that could not be read
# stays in the sheet, marked, rather than disappearing. Nothing is filed,
# submitted or sent: the sheet is written where he can open it and the rest
# is his.

CATEGORIES = (
    ("food", ("restaurant", "kitchen", "cafe", "café", "coffee", "bistro",
              "pizzeria", "trattoria", "dhaba", "bakery", "meal", "lunch",
              "dinner", "breakfast", "food", "swiggy", "zomato", "dominos",
              "mcdonald", "kfc", "starbucks")),
    ("fuel", ("fuel", "petrol", "diesel", "indianoil", "iocl", "shell",
              "cng", "gas station")),
    ("travel", ("uber", "ola", "lyft", "taxi", "cab", "metro", "rail",
                "irctc", "flight", "airline", "airways", "hotel", "stay",
                "booking", "makemytrip", "airbnb", "parking", "toll")),
    ("groceries", ("supermarket", "grocer", "mart", "bigbasket", "dmart",
                   "vegetables", "milk", "kirana")),
    ("office", ("stationery", "printer", "paper", "ink", "amazon", "staples",
                "courier", "postage", "software", "subscription", "domain",
                "hosting")),
    ("utilities", ("electricity", "water bill", "broadband", "internet",
                   "mobile", "recharge", "airtel", "jio", "vodafone")),
)

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
     "nov", "dec"), start=1)}


def category_of(rec: Receipt) -> str:
    """A category from the vendor and the lines, never from a model's guess."""
    hay = " ".join([rec.vendor or ""] + [ln.label for ln in rec.lines]).lower()
    for name, words in CATEGORIES:
        if any(w in hay for w in words):
            return name
    return "other"


def day_of(rec: Receipt) -> tuple:
    """(sort key, date as printed). An unreadable date sorts last."""
    import datetime as _dt
    s = (rec.date or "").strip()
    m = re.search(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\b", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        try:
            return _dt.date(y, mo, d).toordinal(), s
        except ValueError:
            pass
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m:
        try:
            return _dt.date(int(m.group(1)), int(m.group(2)),
                            int(m.group(3))).toordinal(), s
        except ValueError:
            pass
    m = re.search(r"(?i)\b(\d{1,2})\s+([a-z]{3,9})\s+(\d{4})\b", s)
    if m and m.group(2)[:3].lower() in _MONTHS:
        try:
            return _dt.date(int(m.group(3)), _MONTHS[m.group(2)[:3].lower()],
                            int(m.group(1))).toordinal(), s
        except ValueError:
            pass
    return 10 ** 9, s


# ------------------------------------------------------------ currency
#
# A receipt with no currency on it is a question, not a guess. The printed
# currency is "printed"; one he told us is "his answer" and says so
# everywhere it appears; one that is only implied - by a GSTIN, a city, the
# language - is offered with its reason and never applied without his yes.

_IMPLIED = (
    ("INR", r"(?i)\b(?:gstin|gst no|pune|mumbai|delhi|bengaluru|bangalore|"
            r"maharashtra|karnataka|india|rupees?)\b",
     "the bill carries Indian details (a GSTIN or an Indian city)"),
    ("EUR", r"(?i)\b(?:trattoria|pizzeria|euro|italia|italiano|france|"
            r"paris|tva)\b|€",
     "the wording on the bill is European"),
    ("GBP", r"(?i)(?:£|\bvat no\b|\blondon\b|\buk\b)",
     "the bill carries a UK VAT number or a pound sign"),
    ("USD", r"(?i)(?:\$|\busa\b|\bcalifornia\b|\bnew york\b|\bsales "
            r"tax\b)",
     "the bill carries a dollar sign or US sales tax"),
)


def implied_currency(rec: Receipt):
    """(currency, reason) a receipt hints at, or None. Never applied."""
    hay = " ".join([rec.vendor or "", rec.date or "", rec.currency or ""]
                   + [ln.label for ln in rec.lines]
                   + list(rec.notes) + list(rec.unread))
    for cur, pattern, why in _IMPLIED:
        if re.search(pattern, hay):
            return cur, why
    return None


def vendor_key(vendor: str) -> str:
    return _norm(vendor)


def expense_row(rec: Receipt, currency: str = "", source: str = "") -> dict:
    """One row of the sheet: what was read, and what is not certain."""
    flags = []
    if rec.unread_lines():
        flags.append("unread line: " + ", ".join(
            f"{ln.label or 'a line'} ({ln.amount or '?'})"
            for ln in rec.unread_lines()))
    if rec.adds_up == "no":
        flags.append(f"lines do not add up: {rec.sum_printed} against "
                     f"{rec.total}, difference {rec.difference.lstrip('-')}")
    if rec.adds_up == "cannot" and not rec.unread_lines():
        flags.append("total not checkable: no readable lines under it")
    if rec.not_a_receipt:
        flags.append("not read as a receipt: " + rec.not_a_receipt)
    if not rec.total:
        flags.append("total not read")
    if rec.unread:
        flags.append("could not read: " + "; ".join(rec.unread))
    key, printed = day_of(rec)
    return {"key": key, "date": printed or "(not read)",
            "seen": 1, "duplicate_of": "",
            "vendor": rec.vendor or "(not read)",
            "amount": rec.total or "",
            "currency": (currency or rec.currency or ""),
            "currency_source": (source if (currency and not rec.currency)
                                else ("printed" if rec.currency else "")),
            "category": category_of(rec),
            "status": "ok" if not flags else "check",
            "time": time_of(rec),
            "lines": lines_fp(rec),
            "page": page_of(rec),
            "part_of": "",
            "note": " | ".join(flags)}


COLUMNS = ("date", "vendor", "amount", "currency", "currency_source",
           "category", "status", "note", "seen", "duplicate_of", "time",
           "part_of")


# ------------------------------------------------------------- duplicates
#
# The same receipt photographed twice is one expense, and counting it twice
# is the kind of error that shows up in a total nobody re-adds. Two photos
# of one receipt differ in their bytes and their framing, so the identity is
# the printed values: the vendor, the printed date and the printed total.
# Two receipts that differ in the date or the amount stay two rows - a near
# miss is flagged for him to decide, never dropped.

def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def fingerprint(vendor: str, date: str, amount: str) -> tuple:
    """The printed identity of a receipt, for spotting it twice."""
    style = decimal_style(amount)
    val = _dec(amount, style)
    day = ""
    m = re.search(r"\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}", str(date or ""))
    if m:
        day = m.group(0)
    return (_norm(vendor), day, str(val) if val is not None else "")


def _row_fp(row: dict) -> tuple:
    return fingerprint(row.get("vendor", ""), row.get("date", ""),
                       row.get("amount", ""))


def time_of(rec: Receipt) -> str:
    """The printed time on the bill, if it has one ("19:42")."""
    m = re.search(r"\b([01]?\d|2[0-3])[:.h]([0-5]\d)\b", rec.date or "")
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else ""


def lines_fp(rec: Receipt) -> str:
    """The items as one comparable string: same items, same bill."""
    parts = []
    for ln in rec.lines:
        style = decimal_style(ln.amount)
        val = _dec(ln.amount, style)
        parts.append(f"{_norm(ln.label)}={val if val is not None else ln.amount}")
    return "|".join(sorted(parts))


def page_of(rec: Receipt) -> int:
    """Which page of the bill this is: 1 unless it says otherwise."""
    hay = " ".join([rec.date or ""] + list(rec.notes) + list(rec.unread))
    m = re.search(r"(?i)\bpage\s*(\d+)\s*(?:of|/)\s*\d+", hay)
    if m:
        try:
            return max(1, int(m.group(1)))
        except ValueError:
            return 1
    if re.search(r"(?i)\b(?:continued|cont\.|page 2)\b", hay):
        return 2
    return 1


def _same_bill(a: dict, b: dict) -> bool:
    """The same printed bill: vendor, date, and the figures it prints.

    A re-photograph can be cropped, dimmed, rotated or taken from another
    angle, and those change the pixels, not the printed facts. What makes it
    the same bill is the vendor, the date, the time when both print one, the
    total and the items."""
    fa, fb = _row_fp(a), _row_fp(b)
    if not fa[0] or fa[0] != fb[0] or fa[1] != fb[1] or fa[2] != fb[2]:
        return False
    ta, tb = str(a.get("time") or ""), str(b.get("time") or "")
    if ta and tb and ta != tb:
        return False
    la, lb = str(a.get("lines") or ""), str(b.get("lines") or "")
    if la and lb and la != lb:
        return False
    return True


def _distinguishes(a: dict, b: dict) -> list:
    """What separates two rows from the same shop on the same day, shown
    from their own figures rather than asserted."""
    out = []
    if str(a.get("time") or "") != str(b.get("time") or ""):
        out.append(f"time {a.get('time') or '(not printed)'} vs "
                   f"{b.get('time') or '(not printed)'}")
    if str(a.get("amount") or "") != str(b.get("amount") or ""):
        out.append(f"total {a.get('amount')} vs {b.get('amount')}")
    la = [x for x in str(a.get("lines") or "").split("|") if x]
    lb = [x for x in str(b.get("lines") or "").split("|") if x]
    if la and lb and la != lb:
        only_a = [x.replace("=", " ") for x in la if x not in lb][:3]
        only_b = [x.replace("=", " ") for x in lb if x not in la][:3]
        bits = []
        if only_a:
            bits.append("this one has " + ", ".join(only_a))
        if only_b:
            bits.append("the other has " + ", ".join(only_b))
        if bits:
            out.append("items differ: " + "; ".join(bits))
    return out


def merge_rows(existing: list, new: list) -> list:
    """Fold the new rows into the sheet, and never merge on a guess.

    One row per bill: an exact repeat (same vendor, date, time, total and
    items) is one row that says it was seen twice. A second bill from the
    same shop on the same day stays its own row, and what separates them -
    the time, the total, the items - is shown. A pair that cannot be settled
    from the printed facts stays two rows and is named uncertain. A second
    page of one bill is not a second expense and not a duplicate: it is
    attached to its first page."""
    rows = [dict(r) for r in existing]
    for r in new:
        r = dict(r)
        r.setdefault("seen", 1)
        r.setdefault("duplicate_of", "")
        r.setdefault("part_of", "")
        fp = _row_fp(r)
        readable = bool(fp[0] and fp[0] != "not read" and fp[2] and fp[1])
        if readable and int(r.get("page") or 1) > 1:
            parent = None
            for old in rows:
                ofp = _row_fp(old)
                if ofp[0] == fp[0] and ofp[1] == fp[1] \
                        and int(old.get("page") or 1) == 1:
                    parent = old
                    break
            if parent is not None:
                r["part_of"] = f"{parent.get('date')} {parent.get('vendor')}"
                r["status"] = "continuation"
                r["note"] = ("second page of the same bill, not a second "
                             "expense")
                add = (f"second page of the same bill "
                       f"({r.get('amount') or '?'}) - not a second expense")
                parent["note"] = (str(parent.get("note") or "") + " | " +
                                  add).strip(" |")
                rows.append(r)
                continue
            r["status"] = "check"
            r["note"] = (str(r.get("note") or "") + f" | page "
                         f"{r.get('page')} of a bill whose first page is not "
                         "in this sheet - check before counting it").strip(" |")
            rows.append(r)
            continue
        same = None
        for old in (rows if readable else []):
            if int(old.get("page") or 1) > 1:
                continue
            if _same_bill(old, r):
                same = old
                break
        if same is not None:
            try:
                same["seen"] = int(same.get("seen") or 1) + 1
            except (TypeError, ValueError):
                same["seen"] = 2
            note = str(same.get("note") or "")
            if note and "counted once" not in note:
                same["note"] = (note + " | two photos of the same receipt, "
                                "counted once")
            continue
        twin = None
        for old in (rows if readable else []):
            ofp = _row_fp(old)
            if ofp[0] and ofp[0] == fp[0] and ofp[1] == fp[1] \
                    and int(old.get("page") or 1) == 1:
                twin = old
                break
        if twin is not None:
            bits = _distinguishes(twin, r)
            # is the difference one a person could see, or a digit read
            # twice? A time or an item separates two bills; a total that
            # differs by a hair may be the same bill read twice, and that is
            # flagged rather than decided here
            tf, tt = str(twin.get("time") or ""), str(r.get("time") or "")
            substantive = bool(tf and tt and tf != tt)
            a, b = _row_fp(twin)[2], fp[2]
            try:
                da, db = Decimal(a), Decimal(b)
                if da and abs(da - db) > max(abs(da) * Decimal("0.02"),
                                             Decimal("1.00")):
                    substantive = True
            except (InvalidOperation, TypeError):
                substantive = True
            if not substantive and a and b and a != b:
                msg = ("possible duplicate of the other row for this shop "
                       f"and day: the totals differ by a hair ({a} vs {b}), "
                       "so one may be a misread of the same bill - check "
                       "before counting both")
                for row in (r, twin):
                    row["status"] = "check"
                    row["note"] = (str(row.get("note") or "") + " | " +
                                   msg).strip(" |")
                r["duplicate_of"] = f"{twin.get('date')} {twin.get('vendor')}"
            elif bits and not substantive and a and a == b:
                msg = ("same shop, day and total with different items - I "
                       "cannot tell one bill read twice from two bills here, "
                       "so both are kept and neither is counted as settled")
                for row in (r, twin):
                    row["status"] = "check"
                    row["note"] = (str(row.get("note") or "") + " | " +
                                   msg).strip(" |")
                r["duplicate_of"] = f"{twin.get('date')} {twin.get('vendor')}"
            elif bits:
                msg = ("second bill from the same shop the same day: " +
                       "; ".join(bits))
                r["note"] = (str(r.get("note") or "") + " | " + msg).strip(" |")
                twin["note"] = (str(twin.get("note") or "") + " | " +
                                msg).strip(" |")
            else:
                r["status"] = "check"
                r["note"] = (str(r.get("note") or "") + " | looks like the "
                             "row for the same shop and day and nothing "
                             "printed tells them apart - check before "
                             "counting both").strip(" |")
                r["duplicate_of"] = f"{twin.get('date')} {twin.get('vendor')}"
        rows.append(r)
    return rows


def _sort_key(row: dict):
    """The date order key for a row, including one read back from the CSV
    (which carries no internal key, only the printed date)."""
    k = row.get("key")
    if isinstance(k, int):
        return k
    return day_of(Receipt(date=str(row.get("date") or "")))[0]


def write_sheet(rows: list, path: str) -> str:
    """The rows as a CSV he can open in any spreadsheet."""
    import csv
    ordered = sorted(rows, key=lambda r: (_sort_key(r),
                                         str(r.get("vendor") or "")))
    for r in ordered:
        # a row whose currency has been settled does not keep saying it has
        # none: the note is the current state, not a history
        if str(r.get("currency") or "").strip():
            r["note"] = re.sub(r"\s*\|?\s*currency not printed", "",
                               str(r.get("note") or "")).strip(" |")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(COLUMNS), extrasaction="ignore")
        w.writeheader()
        for r in ordered:
            w.writerow(r)
    return path


def sheet_total_detail(rows: list) -> dict:
    """The total, and every row that makes it less than the whole spend.

    A NUMBER THAT LOOKS COMPLETE IS WORSE THAN NO NUMBER (12-16): the total
    used to say "partial" and leave it there, so a row whose lines did not
    add up was silently inside the figure and a row with no amount read was
    silently outside it. Both are named now - the ones it counts but could
    not check, and the ones it could not add at all."""
    style = decimal_style(*[r["amount"] for r in rows if r["amount"]])
    got = Decimal("0")
    unchecked, dropped, counted = [], [], 0
    for r in rows:
        if str(r.get("status") or "") == "continuation" \
                or str(r.get("part_of") or "").strip():
            continue                      # a second page is not an expense
        v = _dec(r["amount"], style)
        if v is None:
            dropped.append((r, "no amount was read" if not str(
                r.get("amount") or "").strip()
                else "the figure could not be read"))
            continue
        got += v
        counted += 1
        if str(r.get("status") or "") != "ok":
            unchecked.append(r)
    return {"total": _grouped(got, style), "style": style,
            "counted": counted, "unchecked": unchecked, "dropped": dropped,
            "certain": not unchecked and not dropped}


def sheet_total(rows: list) -> tuple:
    """(total string, certain?) - a total over a marked row is partial."""
    d = sheet_total_detail(rows)
    return d["total"], d["certain"]


def _name_rows(rows: list, with_amount: bool = True) -> str:
    """The rows by name, so a total can say which ones it is short of."""
    bits = []
    for item in rows:
        r, why = item if isinstance(item, tuple) else (item, "")
        # a row with no vendor read is named by its photo, not "(no vendor)"
        name = str(r.get("vendor") or "").strip()
        if not name or name == "(not read)":
            import os as _os
            name = _os.path.basename(str(r.get("photo") or "").strip()) \
                or "(no vendor)"
        if with_amount and not why:
            amt = str(r.get("amount") or "").strip()
            cur = str(r.get("currency") or "").strip()
            bits.append(f"{name} {amt} {cur}".strip())
        else:
            bits.append(f"{name} - {why}" if why else name)
    if len(bits) > 4:
        return ", ".join(bits[:4]) + f" and {len(bits) - 4} more"
    return ", ".join(bits)


def category_totals(rows: list) -> dict:
    """{currency: {category: {"total": Decimal, "count": n, "unchecked": n}}}

    THE SHEET HE COULD FILE (12-16): a list of rows still needs him to add up
    the food, then the fuel, then the rest. The subtotals are here, per
    category, and per currency - two currencies are never added together."""
    out = {}
    for r in rows:
        if str(r.get("status") or "") == "continuation" \
                or str(r.get("part_of") or "").strip():
            continue
        amount = str(r.get("amount") or "").strip()
        cur = str(r.get("currency") or "").strip().upper() or "(none)"
        style = decimal_style(amount)
        v = _dec(amount, style)
        if v is None:
            continue                      # named as left out, in no total
        cat = str(r.get("category") or "other").strip() or "other"
        b = out.setdefault(cur, {}).setdefault(
            cat, {"total": Decimal("0"), "count": 0, "unchecked": 0,
                  "style": style})
        b["total"] += v
        b["count"] += 1
        if str(r.get("status") or "") != "ok":
            b["unchecked"] += 1
    return out


def category_report(rows: list) -> str:
    """The subtotals, said so he never has to re-add anything by hand."""
    tot = category_totals(rows)
    if not tot:
        return ""
    out = []
    for cur in sorted(tot):
        label = "" if cur == "(none)" else f" {cur}"
        head = f"Totals by category{label}:"
        out.append(head)
        cats = sorted(tot[cur].items(), key=lambda kv: (-kv[1]["total"],
                                                        kv[0]))
        for cat, b in cats:
            line = (f"- {cat}: {_grouped(b['total'], b['style'])}{label}"
                    f" across {b['count']} receipt(s)")
            if b["unchecked"]:
                line += (f" [{b['unchecked']} of them not checked - named "
                         "above]")
            out.append(line)
    if len(tot) > 1:
        out.append("Each currency has its own subtotals: I have not added one "
                   "currency to another.")
    return "\n".join(out)


def sheet_report(path: str, rows: list) -> str:
    """Where the sheet is, what is in it, and what is marked."""
    d = sheet_total_detail(rows)
    total, certain = d["total"], d["certain"]
    marked = [r for r in rows if r["status"] != "ok"]
    line = f"{len(rows)} receipt(s), in date order"
    if total:
        line += f", total {total}"
    if not certain:
        # A PARTIAL TOTAL SAYS WHAT IT IS SHORT OF, IN THE SAME BREATH
        short = []
        if d["unchecked"]:
            short.append(f"it counts {len(d['unchecked'])} row(s) that could "
                         f"not be checked ({_name_rows(d['unchecked'])})")
        if d["dropped"]:
            short.append(f"leaves out {len(d['dropped'])} row(s) it could "
                         f"not add ({_name_rows(d['dropped'], False)})")
        line += (" - the total is partial: " + " and ".join(short)
                 + ". It is not the whole spend.")
    out = [f"Sheet written to: {path}", line,
           "Columns: date, vendor, amount, currency, category, status, note."]
    for r in sorted(rows, key=lambda r: (_sort_key(r),
                                        str(r.get("vendor") or ""))):
        line = (f"- {r['date']} - {r['vendor']} - {r['amount'] or '?'}"
                f" {r['currency']}".rstrip() + f" - {r['category']}")
        try:
            seen = int(r.get("seen") or 1)
        except (TypeError, ValueError):
            seen = 1
        if seen > 1:
            line += f"  [seen {seen} times, counted once]"
        note = str(r.get("note") or "").strip()
        if str(r.get("status") or "") == "continuation":
            line += f"  [{note or 'second page of the same bill, not counted'}]"
        elif str(r.get("status") or "") != "ok":
            line += f"  [check: {note}]" if note else "  [check]"
        elif note:
            line += f"  [{note}]"
        out.append(line)
    cats = category_report(rows)
    if cats:
        out.append(cats)
    again = [r for r in rows if int(r.get("seen") or 1) > 1]
    if again:
        # THE SAME RECEIPT AGAIN IS ONE EXPENSE, AND SAYING SO IS THE POINT
        # (12-16): the row already said "seen 2 times, counted once" in its
        # bracket; the sheet now says it in a sentence he can act on, and
        # names which receipt it was.
        named = ", ".join(
            f"{str(r.get('vendor') or '(no vendor)').strip()} "
            f"{str(r.get('amount') or '').strip()}".strip()
            for r in again[:4])
        out.append(
            f"{len(again)} receipt(s) were sent more than once and are one "
            f"expense each, counted once: {named}. Nothing was added twice.")
    if marked:
        out.append(f"{len(marked)} row(s) carry a mark: they are in the sheet, "
                   "not skipped, and the note column says what to check.")
    out.append("Nothing was filed, submitted or sent: the sheet is yours to "
               "use.")
    return "\n".join(out)


# --------------------------------------------------------------- totals
#
# What he spent, from the sheet's own figures. The arithmetic is here, not
# in a model's head, and it is shown: the figures that went in, the sum they
# came to, and every row that was left out and why. Two currencies are never
# added into one number - a row in another currency is its own total, and a
# row with no currency printed cannot be added to any of them.

_MONTH_NAMES = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"), start=1)}


def parse_period(text: str) -> tuple:
    """(year or None, month or None, label) from a phrase like "december",
    "Dec 2026", "2026-12" or "12/2026"."""
    s = " ".join(str(text or "").lower().split())
    if not s:
        return None, None, "all of it"
    m = re.search(r"\b(20\d\d)[-/](\d{1,2})\b", s)
    if m:
        return int(m.group(1)), int(m.group(2)), s
    m = re.search(r"\b(\d{1,2})[/-](20\d\d)\b", s)
    if m:
        return int(m.group(2)), int(m.group(1)), s
    year = None
    ym = re.search(r"\b(20\d\d)\b", s)
    if ym:
        year = int(ym.group(1))
    for name, num in _MONTH_NAMES.items():
        if name[:3] in s or name in s:
            return year, num, s
    return year, None, s


def _row_month(row: dict):
    """(year, month) from the row's printed date, or None."""
    key = _sort_key(row)
    if not isinstance(key, int) or key >= 10 ** 9:
        return None
    import datetime as _dt
    d = _dt.date.fromordinal(key)
    return d.year, d.month


def totals_of(rows: list, period: str = "", category: str = "") -> dict:
    """{buckets: {currency: {...}}, excluded: [...], label, matched, ...}"""
    year, month, label = parse_period(period)
    cat = str(category or "").strip().lower()
    out = {"buckets": {}, "excluded": [], "label": label, "matched": 0,
           "matched_rows": [], "period": period, "category": cat}
    for r in rows:
        ym = _row_month(r)
        if month and (ym is None or ym[1] != month):
            continue
        if year and (ym is None or ym[0] != year):
            continue
        if cat and str(r.get("category") or "").lower() != cat:
            continue
        out["matched"] += 1
        out["matched_rows"].append(r)
        amount = str(r.get("amount") or "").strip()
        cur = str(r.get("currency") or "").strip().upper()
        whys = []
        if str(r.get("status") or "") == "continuation" \
                or str(r.get("part_of") or "").strip():
            out["excluded"].append(
                (r, "second page of the same bill, not a second expense"))
            continue
        if not amount:
            whys.append("no total was read")
        elif str(r.get("status") or "") != "ok":
            whys.append(str(r.get("note") or "marked check"))
        if not cur:
            whys.append("no currency printed and none from you, so it cannot "
                        "be added to a total")
        why = "; ".join(whys)
        if why:
            out["excluded"].append((r, why))
            continue
        style = decimal_style(amount)
        val = _dec(amount, style)
        if val is None:
            out["excluded"].append((r, "the figure could not be parsed"))
            continue
        b = out["buckets"].setdefault(cur, {"total": Decimal("0"),
                                            "count": 0, "parts": [],
                                            "style": style})
        b["total"] += val
        b["count"] += 1
        b["parts"].append((amount, style))
    return out


def _grouped(total: Decimal, style: str) -> str:
    """A sum printed the way the receipts print: 1.234,56 or 1,234.56."""
    plain = f"{total:,.2f}"                    # 1,234.56
    if style == "eu":
        plain = plain.replace(",", "\x00").replace(".", ",").replace(
            "\x00", ".")
    return plain


def _sum_in_style(parts: list, style: str) -> tuple:
    """(sum printed in the receipt's convention, the sum it did as text)."""
    total = Decimal("0")
    for amount, st in parts:
        v = _dec(amount, st)
        if v is not None:
            total += v
    return _grouped(total, style), " + ".join(a for a, _s in parts)


def totals_report(rows: list, period: str = "", category: str = "",
                  sheet: str = "") -> str:
    """The answer: the total, the receipts behind it, and what is not in it."""
    t = totals_of(rows, period, category)
    label = t["label"]
    scope = []
    if t["category"]:
        scope.append(f"on {t['category']}")
    if t["period"]:
        scope.append(f"in {label}")
    head = "Spent" + ((" " + " ".join(scope)) if scope else "")
    if not t["matched"]:
        where = f" (the sheet is {sheet})" if sheet else ""
        return (f"{head}: there are no receipts in that period{where}. "
                "Nothing was added up.")
    lines = []
    if not t["buckets"]:
        lines.append(f"{head}: nothing I can add up - every matching row is "
                     "excluded below.")
    for cur, b in sorted(t["buckets"].items()):
        printed, parts = _sum_in_style(b["parts"], b["style"])
        lines.append(f"{head}: {printed} {cur} across {b['count']} "
                     "receipt(s).")
        lines.append(f"  Sum: {parts} = {printed} {cur}.")
    if len(t["buckets"]) > 1:
        lines.append("Each currency is its own total: I have not added one "
                     "currency to another.")
    if t["excluded"]:
        lines.append(f"Not included ({len(t['excluded'])} row(s)):")
        for r, why in t["excluded"]:
            lines.append(f"- {r.get('date')} {r.get('vendor')} "
                         f"{r.get('amount') or '(no amount)'} "
                         f"{r.get('currency') or ''}".rstrip()
                         + f" - {why}")
    summary = currency_summary(t["matched_rows"])
    if summary:
        lines.append(summary)
    if t["buckets"]:
        lines.append("The total is arithmetic on the sheet's own figures, in "
                     "each receipt's own decimal convention.")
    return "\n".join(lines)


def apply_currency(rows: list, vendor: str, currency: str,
                   source: str = "his answer") -> tuple:
    """Put a currency on the rows for one vendor, and say which changed.

    A printed currency is never overwritten: the receipt said it. A row that
    carries his answer is updated, which is how a correction reaches the
    rows a wrong answer was applied to."""
    key = vendor_key(vendor)
    changed = []
    for r in rows:
        if vendor_key(r.get("vendor", "")) != key or not key:
            continue
        if str(r.get("currency_source") or "") == "printed":
            continue
        if str(r.get("currency") or "") == currency:
            continue
        r["currency"] = currency
        r["currency_source"] = source
        changed.append(r)
    return rows, changed


def currency_summary(rows: list) -> str:
    """How many rows carry a printed currency and how many carry his."""
    printed = sum(1 for r in rows
                  if str(r.get("currency_source") or "") == "printed")
    his = sum(1 for r in rows
              if str(r.get("currency_source") or "") == "his answer")
    none = sum(1 for r in rows if not str(r.get("currency") or "").strip())
    bits = []
    if printed:
        bits.append(f"{printed} row(s) with the currency printed on the "
                    "receipt")
    if his:
        bits.append(f"{his} row(s) with the currency you gave")
    if none:
        bits.append(f"{none} row(s) with no currency")
    return ("Currencies: " + ", ".join(bits) + ".") if bits else ""
