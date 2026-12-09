"""Rows we hold, and the document rendered from them.

The model does not write the document. It returns rows as data, this module
holds them, and the PDF and the covering sentence are rendered from those
rows. A fare that is not in a row cannot be printed, because the renderer
only prints what it holds; a count is the length of the list, so it cannot
disagree with the list it describes; a cell holds one value because the
shape admits one.

If the rendered document and the data disagree, the document is wrong. The
renderer declares the fields it needs and refuses to render without them,
because a template that reads what it happens to find prints a confident
blank.

The guards built while the document was someone else's text do not go away:
they move to the point where a row is accepted, which is the only place a
check can refuse something. After acceptance the document is ours and
cannot be wrong in the way a parsed table can.

Two readers still diverge on purpose. A row is accepted strictly, because a
false row costs a table. A claim about the rows is read generously, because
a false claim costs a sentence.

Where the rows come from is a boundary worth naming: Indian domestic
schedules are openly available (the DGCA/AirSewa snapshot on data.gov.in,
which states which flights exist and never a price), while fares come from
pages and must be extracted by column rather than read by a model. The
reader is not in this module: it hands over a shape, and this module decides
whether that shape is a row.
"""

from __future__ import annotations

import re

# an airline designator any schedule uses. Anything outside this set is an
# invented identifier rather than a flight number, whatever its digits.
_AIRLINES = {
    "6E": "IndiGo", "AI": "Air India", "IX": "Air India Express",
    "QP": "Akasa Air", "SG": "SpiceJet", "UK": "Vistara",
    "I5": "AirAsia India", "G8": "Go First", "9I": "Alliance Air",
    "S5": "Star Air", "EK": "Emirates", "EY": "Etihad", "QR": "Qatar",
    "SQ": "Singapore Airlines", "TG": "Thai", "MH": "Malaysia",
    "BA": "British Airways", "LH": "Lufthansa", "AF": "Air France",
    "KL": "KLM", "TK": "Turkish", "CX": "Cathay", "NH": "ANA",
    "JL": "Japan Airlines", "KE": "Korean Air", "OZ": "Asiana",
    "QF": "Qantas", "NZ": "Air New Zealand", "AC": "Air Canada",
    "UA": "United", "AA": "American", "DL": "Delta", "WN": "Southwest",
    "SU": "Aeroflot", "SV": "Saudia", "WY": "Oman Air", "G9": "Air Arabia",
    "FZ": "Flydubai", "J9": "Jazeera", "XY": "flynas", "VJ": "VietJet",
    "AK": "AirAsia", "FD": "Thai AirAsia", "SL": "Thai Lion",
}

# a cell holds one value: two of anything is our uncertainty handed to him
_TWO_VALUES = re.compile(r"\d\s*/\s*\d")
# an IATA designator is two characters. A three-letter prefix is an ICAO
# code or an invention, and "AKJ1802" reads as a flight number to anyone
# scanning the table, so it is refused whatever its digits say.
_FLIGHT = re.compile(r"([A-Z0-9]{2})\s?-?\s?(\d{2,4}[A-Z]?)")
_FLIGHT3 = re.compile(r"([A-Z]{3})\s?-?\s?(\d{2,4}[A-Z]?)")

# every field the table prints. A row missing one prints "not stated" in
# that cell and nothing else - the renderer never reads a field it did not
# declare.
FIELDS = ("flight", "airline", "dep", "arr", "duration", "fare")


def _clock(v):
    """Minutes from midnight, from an int, "HH:MM" or "HH.MM". None when the
    value is not one time."""
    if v is None or v == "":
        return None
    if isinstance(v, int):
        return v if 0 <= v < 1440 else None
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", str(v).strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h < 24 and 0 <= mi < 60):
        return None
    return h * 60 + mi


def _hhm(mins):
    return f"{int(mins) // 60:02d}:{int(mins) % 60:02d}"


class Row:
    """One flight row, as data. Every field is optional; a field that was
    not sourced says so, and nothing downstream can invent one."""

    __slots__ = ("dep", "arr", "flight", "airline", "fare", "fare_source",
                 "date", "unattributed")

    def __init__(self, dep=None, arr=None, flight="", airline="", fare=None,
                 fare_source="", date="", unattributed=False):
        self.dep = _clock(dep)
        self.arr = _clock(arr)
        self.flight = str(flight or "").strip().upper().replace("-", " ")
        self.airline = str(airline or "").strip()
        if fare in (None, ""):
            self.fare = None
        else:
            # one number in the cell: "6,965", "Rs 6,965" and 6965 are the
            # same fare, and anything else was refused at accept()
            self.fare = int(str(fare).replace(",", "").replace("\u20b9", "")
                            .replace("Rs", "").strip())
        self.fare_source = str(fare_source or "").strip()
        self.date = str(date or "").strip()
        self.unattributed = bool(unattributed or (self.fare is not None
                                                  and not self.fare_source))

    @property
    def duration(self):
        """Minutes in the air, computed from the row's own two times and
        never read from the source. The arrival may fall on the next day:
        23:50 to 01:20 is ninety minutes, not a negative number."""
        if self.dep is None or self.arr is None:
            return None
        return (self.arr - self.dep) % 1440

    def overnight(self):
        return (self.dep is not None and self.arr is not None
                and self.arr < self.dep)

    def __repr__(self):
        d = _hhm(self.dep) if self.dep is not None else "--"
        a = _hhm(self.arr) if self.arr is not None else "--"
        return f"Row({self.flight or '?'} {d}-{a} fare={self.fare})"


def accept(raw, cited_sources=None):
    """(row, problems). A row is accepted only when its own fields hold
    together; the problems are the reasons it was not."""
    cited = [str(s) for s in (cited_sources or [])]
    problems = []
    for key in ("dep", "arr", "fare", "flight", "airline"):
        v = raw.get(key)
        if v not in (None, "") and _TWO_VALUES.search(str(v)):
            problems.append(f"the {key} cell holds two values ({v}): a "
                            "cell holds one")
    dep, arr = _clock(raw.get("dep")), _clock(raw.get("arr"))
    if raw.get("dep") not in (None, "") and dep is None:
        problems.append(f"the departure {raw.get('dep')!r} is not one time")
    if raw.get("arr") not in (None, "") and arr is None:
        problems.append(f"the arrival {raw.get('arr')!r} is not one time")
    if dep is not None and arr is not None:
        span = (arr - dep) % 1440
        if span == 0 or span > 12 * 60:
            problems.append(f"{_hhm(dep)} to {_hhm(arr)} is not a flight")
    flight = str(raw.get("flight") or "").strip().upper().replace("-", " ")
    if flight:
        m = _FLIGHT.fullmatch(flight)
        if m and m.group(1) not in _AIRLINES:
            problems.append(f"{flight} is not an airline code any schedule "
                            "uses")
        elif not m and _FLIGHT3.fullmatch(flight):
            problems.append(f"{flight} is not an airline code any schedule "
                            "uses")
    fare = raw.get("fare")
    if fare not in (None, ""):
        try:
            fare_i = int(str(fare).replace(",", "").replace("\u20b9", "")
                         .replace("Rs", "").strip())
        except (TypeError, ValueError):
            problems.append(f"the fare {fare!r} is not a number")
            fare_i = None
        if fare_i is not None and fare_i <= 0:
            problems.append("a fare of zero is not a fare")
    src = str(raw.get("fare_source") or "").strip()
    if src and cited and not any(src.lower() in c.lower()
                                 or c.lower() in src.lower() for c in cited):
        problems.append(f"the fare is attributed to {src}, which the "
                        "document does not cite")
    if problems:
        return None, problems
    return Row(dep=raw.get("dep"), arr=raw.get("arr"), flight=flight,
               airline=raw.get("airline") or "", fare=fare,
               fare_source=src, date=raw.get("date") or ""), []


def accept_all(raws, cited_sources=None):
    """(rows, rejected) where rejected is [(raw, problems)]. A row that
    cannot be accepted costs that row, never the answer."""
    rows, rejected = [], []
    for raw in raws or []:
        if not isinstance(raw, dict):
            rejected.append((raw, ["not a row"]))
            continue
        row, problems = accept(raw, cited_sources)
        if row is None:
            rejected.append((raw, problems))
        else:
            rows.append(row)
    return rows, rejected


def in_window(rows, lo, hi):
    return [r for r in rows if r.dep is not None and lo <= r.dep <= hi]


def render_body(rows, notes=None):
    """The table, from the rows we hold. No cell accepts free text: every
    value comes from a declared field, so a number we do not hold cannot
    appear."""
    if not rows:
        return "No rows to list."
    out = ["| Flight | Airline | Departs | Arrives | Duration | Fare |",
           "| --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        dur = r.duration
        fare = "not stated"
        if r.fare is not None:
            fare = f"Rs {r.fare:,}"
            if r.unattributed:
                fare += " (unattributed)"
        cells = [
            r.flight or "not stated",
            r.airline or "not stated",
            _hhm(r.dep) if r.dep is not None else "not stated",
            _hhm(r.arr) if r.arr is not None else "not stated",
            f"{dur // 60}h {dur % 60:02d}m" if dur is not None
            else "not stated",
            fare,
        ]
        assert len(cells) == len(FIELDS), "a row prints every declared field"
        out.append("| " + " | ".join(cells) + " |")
    for n in notes or []:
        out.append("")
        out.append(n)
    return "\n".join(out)


def cover(rows, title=""):
    """The covering sentence, from the same rows the table was rendered
    from: it cannot name a flight the list does not hold, and it cannot
    assert a fare the rows disclaim."""
    if not rows:
        return "There are no rows I could check in this document."
    n = len(rows)
    head = "One flight" if n == 1 else f"{n} flights"
    bits = []
    for r in rows[:3]:
        name = r.flight or r.airline or "a flight"
        when = _hhm(r.dep) if r.dep is not None else "an unstated time"
        bit = f"{name} at {when}"
        if r.fare is not None:
            bit += (f" (Rs {r.fare:,})" if not r.unattributed
                    else f" (Rs {r.fare:,}, unattributed)")
        bits.append(bit)
    tail = "." if n <= 3 else f", and {n} in all."
    return f"{head}: " + "; ".join(bits) + tail
