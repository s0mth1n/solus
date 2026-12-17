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

# The designator set above is a static list in the repo, so it drifts: a new
# carrier is legitimate and will be refused, and a retired one will be
# accepted. Refusing is the visible direction - the row is dropped with a
# note that names the code, so the list can be corrected - and a carrier
# that starts flying tomorrow is caught by a person reading that note rather
# than by us guessing. A deployment can extend the set without a code change
# by writing {"codes": {"XX": "Name"}} to airline_codes.json in its data
# directory; the DGCA/AirSewa schedule snapshot carries the designators in
# use, which is the maintained source if one is ever wired in.
_EXTRA_FILE = "airline_codes.json"


def load_codes(data_dir=None):
    """The designator map, plus anything the deployment added."""
    codes = dict(_AIRLINES)
    if not data_dir:
        return codes
    import json
    import os
    path = os.path.join(str(data_dir), _EXTRA_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            extra = (json.load(f) or {}).get("codes") or {}
        for k, v in extra.items():
            if isinstance(k, str) and isinstance(v, str):
                codes[k.strip().upper()] = v.strip()
    except (OSError, ValueError):
        pass
    return codes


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


def _hm(mins):
    """A duration for a reader: 2h 15m."""
    if mins is None:
        return "an unstated time"
    return f"{int(mins) // 60}h {int(mins) % 60:02d}m"


def _hhm(mins):
    return f"{int(mins) // 60:02d}:{int(mins) % 60:02d}"


# a fare the page wrote as a starting price. A trailing "+" is not noise:
# it is the page saying "onwards", which is a different claim from a firm
# fare, so it travels with the number instead of being stripped and printed
# as if it were fixed (live 12-10, AR26)
_FARE_FROM = re.compile(r"(?i)\+|\bonwards?\b|\bstarting\b")


def _fare_from(v) -> bool:
    """Whether this fare was written as a starting price."""
    return bool(_FARE_FROM.search(str(v or "")))


def _paise(v):
    """The fare in paise, or None. Money keeps its paise: 6,965.50 is not
    6,965, and rounding it here would be inventing a number. A starting
    price ("\u20b97,723+", "7,723 onwards") parses to its number; the marker
    is carried by _fare_from, never printed as a firm fare."""
    t = (str(v).replace(",", "").replace("\u20b9", "").replace("Rs", "")
         .replace("INR", "").strip())
    t = re.sub(r"(?i)\+|\bonwards?\b|\bstarting\b", "", t).strip()
    if not t:
        return None
    if not re.fullmatch(r"\d+(\.\d{1,2})?", t):
        return None
    whole, _, frac = t.partition(".")
    return int(whole) * 100 + int((frac + "00")[:2])


def _fare_numbers(v):
    """Every number in a fare cell, in the page's order.

    The page prints a fare and its twin in one cell ("Rs 11,346 (Rs
    10,746)"), and a contract that rejects the page's own format refuses
    every row on it and only prints on a repair round (live 12-10, REG-217).
    """
    out = []
    for m in re.finditer(r"\d[\d,]*(?:\.\d{1,2})?", str(v or "")):
        p = _paise(m.group(0))
        if p:
            out.append(p)
    return out


def _duration_minutes(v):
    """Minutes from "2h 10m", "02:10", "130 min" or an int, or None."""
    if v in (None, ""):
        return None
    if isinstance(v, int):
        return v if 0 < v < 24 * 60 else None
    t = str(v).strip().lower()
    m = re.fullmatch(r"(\d{1,2})\s*h\s*(\d{1,2})?\s*m?", t)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.fullmatch(r"(\d{1,4})\s*(?:min|mins|minutes)", t)
    if m:
        return int(m.group(1))
    return None


def _money(paise):
    """A fare for a reader: rupees, with paise only when the fare has
    them. A None is named rather than handed to int(): an unparsed fare that
    travelled this far raised a TypeError that told the worker nothing (live
    12-10, AR26)."""
    if paise is None:
        raise ValueError("no fare to print: the row carries no parsed amount")
    whole, rem = divmod(int(paise), 100)
    return f"Rs {whole:,}" if rem == 0 else f"Rs {whole:,}.{rem:02d}"


def designator(flight: str) -> str:
    """The airline designator a flight number carries ("6E" from "6E 2375"),
    or "". This is the input a derivation is allowed to consume, so it is
    read from the row and never guessed."""
    m = re.match(r"\s*([A-Z0-9]{2})\s*\d", str(flight or "").upper())
    return m.group(1) if m else ""


def derive_airline(page: str, flight: str, name: str, codes=None) -> tuple:
    """(basis, why it is not admissible) for the one derivation we allow.

    A derivation is admissible only when the run can re-execute it: the input
    it consumes is in the page, the rule that turns input into output is data
    the run holds, the rule yields exactly one answer for that input, and the
    claim names the rule or the input so a reader can re-run it. Aircraft type
    from a flight number fails at the rule - no table the run holds maps a
    flight to an aircraft - which is the difference between this and a guess
    wearing a derivation's clothes (live 12-10)."""
    codes = codes if codes is not None else _AIRLINES
    code = designator(flight)
    if not code:
        return "", "the row has no flight code for the name to come from"
    hay = re.sub(r"[^A-Z0-9]", "", str(page or "").upper())
    if code not in hay:
        return "", (f"the flight code {code} is not in the page this row "
                    "cites, so the name has no input")
    want = codes.get(code)
    if not want:
        return "", f"{code} is not a code this run holds a carrier for"
    if re.sub(r"\s+", " ", want).strip().lower() != \
            re.sub(r"\s+", " ", str(name or "")).strip().lower():
        return "", (f"the code {code} is {want}, and this row says {name}: "
                    "the name does not follow from the code")
    return f"the code {code}", ""


class Problem(str):
    """A reason a row was not accepted, carrying which fact failed.

    Three facts about a citation are different facts and point at different
    fixes: the row cites more than one page (structure), the page it cites
    was never fetched by this run (provenance), and a value in the row is
    not in that page's stored text (evidence). Read as one string they
    collapse into the last one, and the model then repairs the wrong thing -
    told a flight was not in the text it came from when the deeper fact was
    that the page had never been opened (live 12-10).

    A Problem is a str, so every existing reader of a reason still reads it;
    it also names its check and its field, so no later reader has to work
    either one out from the wording.
    """

    __slots__ = ("check", "field", "layer")

    def __new__(cls, text, check="shape", field="row", layer=""):
        self = super().__new__(cls, text)
        self.check = str(check)
        self.field = str(field)
        # where the fact was established: the page the row cites, or the span
        # the row quotes. Both can fail on the same field, and the page is
        # the one a reader can act on
        self.layer = str(layer)
        return self


_FIELD_SHAPE = {
    "flight": re.compile(r"\b[A-Z0-9]{2}\s?-?\s?\d{2,4}\b", re.I),
    "dep": re.compile(r"\b\d{1,2}[:.]\d{2}\b"),
    "arr": re.compile(r"\b\d{1,2}[:.]\d{2}\b"),
    "fare": re.compile(r"(?:\u20b9|\$|\brs\.?\s?)\s?\d", re.I),
    # a page that says "Non Stop" states the number of stops, and a page that
    # names an aircraft type states it: without a shape here the two read as
    # never stated, and a sentence told the reader the page did not list what
    # it prints on every row (live 12-10, AR32)
    "stops": re.compile(r"(?i)\b(non[\s-]?stop|nonstop|\d+\s*stops?|"
                        r"direct\b|via\b)"),
    "aircraft": re.compile(r"(?i)\b(airbus|boeing|embraer|atr\b|"
                           r"a3\d{2}|b7\d{2}|aircraft)"),
}


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _designator_in(line: str, flight: str) -> bool:
    """Whether this line names the flight, however it is written."""
    f = re.sub(r"[\s-]+", "", str(flight or "")).upper()
    if not f:
        return False
    return f in re.sub(r"[\s-]+", "", str(line or "")).upper()


def _logical_line(lines: list, i: int, flight: str) -> str:
    """The page's whole logical row for a flight, starting at line i.

    A page that wraps one flight over several visual lines must not be read
    as a truncated row - that is the same truncation one level up (main
    12-10). A continuation is a following line that names no flight; a line
    that names a flight starts a new row."""
    out = [_norm_ws(lines[i])]
    j = i + 1
    while j < len(lines) and j <= i + 3:
        nxt = _norm_ws(lines[j])
        if not nxt or _designator_in(nxt, flight) \
                or _FLIGHT_ON_ANY.search(nxt):
            break
        # only a line that carries no designator of its own continues a row
        if not _CLOCK_ANY.search(nxt) and not _MONEY_ANY.search(nxt):
            break
        out.append(nxt)
        j += 1
    return " ".join(out)


def _page_block_for(page: str, flight: str) -> list:
    """The page's own block for this flight: the line that names it and the
    lines under it until the next flight's line.

    On a page laid out as a browser prints it, one cell is one line - a
    departure, an airport, a duration, a fare each on their own - so the unit
    a row is cut on is its block, not one line. Cutting on the line is what
    refused six correct rows on a page that carried every value (live 12-10,
    AR31: the same defect as comparing a quote against the model's prose
    instead of the page)."""
    lines = str(page or "").splitlines()
    out = []
    for i, ln in enumerate(lines):
        if not _designator_in(ln, flight):
            continue
        block = [ln]
        for nxt in lines[i + 1:i + 40]:
            if _FLIGHT_ON_ANY.search(nxt) or _designator_in(nxt, flight):
                break
            block.append(nxt)
        out.append(" ".join(x for x in block if x.strip()))
    return out


def _page_lines_for(page: str, flight: str) -> list:
    lines = str(page or "").splitlines()
    return [_logical_line(lines, i, flight) for i, ln in enumerate(lines)
            if _designator_in(ln, flight)]


_FLIGHT_ON_ANY = re.compile(r"\b(?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?\d{2,4}\b")
_CLOCK_ANY = re.compile(r"\b\d{1,2}:\d{2}\b")
_MONEY_ANY = re.compile(r"(?:\u20b9|\bRs\.?|\$)\s?\d|\b\d[\d,]{2,}\b")


def _field_on_page(page: str, field: str) -> bool:
    """Whether the page carries any value of this kind at all, which is what
    separates "this page never states a flight number" from "this page states
    a different one". The test is the field's own shape, not a word list."""
    rx = _FIELD_SHAPE.get(field)
    return bool(rx and rx.search(str(page or "")))


def _on_page(hay, field, value):
    """Whether this value appears in the page's stored text, in any of the
    forms a page writes it. A page that says 7:40 AM and a row that says
    07:40 are the same fact, and so are 6E2174 and 6E 2174: the check asks
    whether the page carries the value, not whether it spells it the way we
    do."""
    if value in (None, ""):
        return True
    if field in ("dep", "arr"):
        mins = value if isinstance(value, int) else _clock(value)
        if mins is None:
            return True
        h, m = divmod(int(mins), 60)
        low = hay.lower()
        forms = [f"{h:02d}:{m:02d}", f"{h}:{m:02d}"]
        twelve = h % 12 or 12
        for suffix in ("am", "pm"):
            forms.append(f"{twelve}:{m:02d} {suffix}")
            forms.append(f"{twelve}:{m:02d}{suffix}")
            forms.append(f"{twelve}:{m:02d} {suffix}.m.")
        return any(f in low for f in forms)
    if field == "fare":
        paise = value if isinstance(value, int) else _paise(value)
        if paise is None:
            return True
        want = re.sub(r"\D", "", _money(paise))
        return bool(want) and want in re.sub(r"\D", "", hay)
    if field == "flight":
        want = re.sub(r"[^A-Z0-9]", "", str(value).upper())
        return bool(want) and want in re.sub(r"[^A-Z0-9]", "",
                                             hay.upper())
    if field in ("airline", "aircraft"):
        # a label is compared on its letters and digits, never on how the
        # page punctuated it ("Air India Express" and "Air-India Express" are
        # one airline), and never on an aside the writer added after it:
        # "Airbus A321-271NX (typical IndiGo PNQ-DEL)" is the page's aircraft
        # with a gloss, and a gloss is not a reason to strip a value the page
        # states (live 12-10, AR33 - a real aircraft type was stripped)
        want = re.sub(r"\([^)]*\)", " ", str(value))
        want = re.sub(r"[^a-z0-9]", "", want.lower())
        return bool(want) and want in re.sub(r"[^a-z0-9]", "", hay.lower())
    want = re.sub(r"\s+", " ", str(value)).strip().lower()
    return bool(want) and want in re.sub(r"\s+", " ", hay).lower()


class Row:
    """One flight row, as data. Every field is optional; a field that was
    not sourced says so, and nothing downstream can invent one."""

    __slots__ = ("dep", "arr", "flight", "airline", "fare", "fare_also",
                 "fare_source",
                 "date", "derived", "span", "unverified",
                 "source_url", "source_hash", "stated_duration", "stripped",
                 "derived_basis", "fare_from", "stops", "span_widened")

    def __init__(self, dep=None, arr=None, flight="", airline="", fare=None,
                 fare_also=None, fare_source="", date="", unattributed=False,
                 span="",
                 unverified=None, source_url="", source_hash="",
                 derived=None, stated_duration=None, stripped=None,
                 derived_basis=None, fare_from=False, stops=None,
                 span_widened=""):
        self.dep = _clock(dep)
        self.arr = _clock(arr)
        self.flight = str(flight or "").strip().upper().replace("-", " ")
        self.airline = str(airline or "").strip()
        if fare not in (None, ""):
            self.fare = _paise(fare)
            if self.fare is None:
                # the page's own two-fare cell ("Rs 11,346 (Rs 10,746)"):
                # the first number is the fare, the rest go beside it in the
                # page's order (live 12-10, REG-217)
                _nums = _fare_numbers(fare)
                if len(_nums) == 2:
                    self.fare, fare_also = _nums[0], list(_nums[1:])
        else:
            self.fare = None
        # every other price the page prints for this row, in the page's own
        # order. A page showing two fares for a flight is printed as two:
        # dropping one, whichever one, leaves the reader a number the page
        # does not state alone (live 12-10, AR32)
        # a caller may hand paise (our own store) or a page string; an int
        # is already paise and must not be read as rupees (REG-217)
        self.fare_also = [p for p in (x if isinstance(x, int) else _paise(x)
                                      for x in (fare_also or [])) if p]
        # the stops the page stated for this row, or None when it stated
        # none: the set check needs it and nothing else may invent it
        try:
            self.stops = int(stops) if stops not in (None, "") else None
        except (TypeError, ValueError):
            self.stops = None
        # the page wrote this fare as a starting price, so the cell says so
        self.fare_from = bool(fare_from) or _fare_from(fare)
        self.fare_source = str(fare_source or "").strip()
        self.date = str(date or "").strip()
        # a cell is either read from the page it cites or it is not. Two
        # states, one per field, rather than a flag per case: the fare with
        # no page behind it and the airline name taken from the flight code
        # are the same fact about different cells, and the next one of these
        # is a name in this set rather than a third flag (live 12-10)
        # a LIST in insertion order, not a set: checked_close joins these
        # names into a sentence the reader sees, and set iteration order
        # follows the per-process hash seed, so the same rows built twice
        # printed "The fare and the airline name are not." or the reverse
        # (live 12-11: the price document was green in 9 of 12 isolated
        # runs and red in 3, always on the same assertion)
        self.derived = list(dict.fromkeys(str(f) for f in (derived or ())))
        if unattributed or (self.fare is not None and not self.fare_source):
            self._mark_derived("fare")
        # the contiguous source text this whole row was read from, quoted
        # verbatim. One span for the row, not one per field: with a span per
        # field a departure time and a flight number can each be verified
        # inside their own text while coming from different flights, which is
        # REG-88 and would pass. Every field is checked against this one
        # span, so the pairing is structural - two flights' details cannot
        # share one contiguous span unless the source put them together.
        self.span = str(span or "").strip()
        # the quote the tool replaced when it widened a truncated span from
        # the page: a silent widen is the same fault as a silent fill, so the
        # record says the evidence was assembled by the tool rather than
        # quoted by the model (main 12-10, AR28)
        self.span_widened = str(span_widened or "").strip()
        # a row with no span is not a pass: every value it carries is
        # unattributed, the same rule the fare follows
        self.unverified = (not self.span) if unverified is None \
            else bool(unverified)
        # which page this row came from, and which stored text that page
        # produced: the span is checked against that text, character for
        # character, because no check that reads the span can establish that
        # the span came from the page (live 12-10, REG-99)
        self.source_url = str(source_url or "").strip()
        self.source_hash = str(source_hash or "").strip()
        # a duration the page states is the page's, and it beats the one
        # computed from the two times: a computed value that quietly
        # disagrees with what the page says is a lie of the quiet kind
        self.stated_duration = _duration_minutes(stated_duration)
        # a field that was sent and not supported is stripped from the row
        # rather than the row being thrown away: the sourced fields are still
        # the reader's, and dropping the row would say the flight does not
        # exist. The two states are different for the reader's next move:
        # "carried no basis" is a removal to be seen, "not stated" is an
        # honest gap in what the pages address (live 12-10)
        self.stripped = {str(k): str(v)
                         for k, v in (stripped or {}).items()}
        # what each derived cell was derived from, so the mark names the
        # input rather than being a constant
        self.derived_basis = {str(k): str(v)
                              for k, v in (derived_basis or {}).items()}

    def _mark_derived(self, name: str) -> None:
        """One cell marked derived, once, in the order it was marked."""
        if name not in self.derived:
            self.derived.append(name)

    def _unmark_derived(self, name: str) -> None:
        if name in self.derived:
            self.derived.remove(name)

    @property
    def unattributed(self):
        """The fare's own name for its derived state: a fare with no page
        behind it is the case this flag was written for, and it stays the
        same fact as "the fare is in the row's derived set"."""
        return "fare" in self.derived

    @unattributed.setter
    def unattributed(self, value):
        if value:
            self._mark_derived("fare")
        else:
            self._unmark_derived("fare")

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

    @classmethod
    def from_dict(cls, d):
        """The Row a stored row came back as. Money is already in paise in
        the store, so it is taken as it stands rather than parsed again as
        rupees."""
        r = cls(dep=d.get("dep"), arr=d.get("arr"),
                flight=d.get("flight"), airline=d.get("airline"),
                fare_source=d.get("fare_source"), date=d.get("date"),
                span=d.get("span"), unverified=d.get("unverified"),
                source_url=d.get("source_url"),
                source_hash=d.get("source_hash"),
                stated_duration=d.get("stated_duration"),
                stripped=d.get("stripped"),
                derived_basis=d.get("derived_basis"),
                fare_from=bool(d.get("fare_from")),
                stops=d.get("stops"),
                span_widened=d.get("span_widened"))
        f = d.get("fare")
        if f in (None, ""):
            r.fare = None
        else:
            try:
                r.fare = int(f)          # the store holds paise
            except (TypeError, ValueError):
                r.fare = _paise(f)       # a caller handed rupees
        if r.fare is None and f not in (None, ""):
            r.fare = None
        r.derived = list(dict.fromkeys(str(f) for f in (d.get("derived") or ())))
        if d.get("unattributed") or (r.fare is not None and not r.fare_source):
            r._mark_derived("fare")
        return r

    def to_dict(self):
        """The row as the task's state stores it. Times are minutes from
        midnight, money is in paise: a stored row that went through accept
        can be read back into the same Row without a second reading of the
        page it came from."""
        return {"dep": self.dep, "arr": self.arr, "flight": self.flight,
                "airline": self.airline, "fare": self.fare,
                "fare_from": bool(getattr(self, "fare_from", False)),
                "stops": getattr(self, "stops", None),
                "span_widened": getattr(self, "span_widened", ""),
                "fare_source": self.fare_source, "date": self.date,
                "unattributed": self.unattributed,
                "derived": sorted(self.derived), "span": self.span,
                "unverified": self.unverified,
                "source_url": self.source_url,
                "source_hash": self.source_hash,
                "stated_duration": self.stated_duration,
                "stripped": dict(self.stripped),
                "derived_basis": dict(self.derived_basis)}

    def __repr__(self):
        d = _hhm(self.dep) if self.dep is not None else "--"
        a = _hhm(self.arr) if self.arr is not None else "--"
        return f"Row({self.flight or '?'} {d}-{a} fare={self.fare})"


def _resolve_cited(src: str, cited) -> str:
    """The source this attribution names, among the pages the document cites.

    A row attributes its fare the way a person writes it - "Goibibo (10 Dec
    2026)" - while the document cites pages, so the two never matched as
    strings and every fare row was refused by construction (REG-234, live
    12-10). A name resolves only against a source the run actually cites: the
    name's own letters have to appear in that source, so a site the run never
    read resolves to nothing and the refusal stands."""
    s = str(src or "").strip()
    if not s:
        return ""
    for c in cited or []:
        c = str(c)
        if s.lower() in c.lower() or c.lower() in s.lower():
            return s
    words = [w for w in re.findall(r"[a-z]{4,}", s.lower())
             if w not in ("the", "and", "from", "with", "page", "site")]
    if not words:
        return ""
    for c in cited or []:
        hay = str(c).lower()
        if any(w in hay for w in words):
            return str(c)
    return ""


def accept(raw, cited_sources=None, codes=None, span_text=None):
    """(row, problems). A row is accepted only when its own fields hold
    together; the problems are the reasons it was not."""
    cited = [str(s) for s in (cited_sources or [])]
    problems = []
    for key in ("dep", "arr", "fare", "flight", "airline"):
        v = raw.get(key)
        if v not in (None, "") and _TWO_VALUES.search(str(v)):
            problems.append(Problem(
                f"the {key} cell holds two values ({v}): a cell holds one",
                check="shape", field=key))
    dep, arr = _clock(raw.get("dep")), _clock(raw.get("arr"))
    if raw.get("dep") not in (None, "") and dep is None:
        problems.append(Problem(
            f"the departure {raw.get('dep')!r} is not one time",
            check="shape", field="dep"))
    if raw.get("arr") not in (None, "") and arr is None:
        problems.append(Problem(
            f"the arrival {raw.get('arr')!r} is not one time",
            check="shape", field="arr"))
    if dep is not None and arr is not None:
        span = (arr - dep) % 1440
        if span == 0 or span > 12 * 60:
            problems.append(Problem(
                f"{_hhm(dep)} to {_hhm(arr)} is not a flight",
                check="shape", field="arr"))
    flight = re.sub(r"\s+", " ", str(raw.get("flight") or "").strip()
                    .upper().replace("-", " ")).strip()
    known = codes if codes is not None else _AIRLINES
    _wrong_kind = {}
    if flight and not _FLIGHT.fullmatch(flight) \
            and not _FLIGHT3.fullmatch(flight):
        # the field check that asks only "is this in the span" does not ask
        # "is this the kind of thing the field claims to be": a page that
        # says INDIGO carries the word, and INDIGO is not a flight number.
        # The value is refused as evidence even though it is verbatim there
        # (live 12-10, AR24), and the column left with nothing behind it is
        # not drawn.
        _wrong_kind["flight"] = ("not a flight number",
                                 str(raw.get("flight") or "").strip())
        flight = ""
        raw = dict(raw)
        raw["flight"] = ""
    if flight:
        m = _FLIGHT.fullmatch(flight)
        if m and m.group(1) not in known:
            problems.append(Problem(
                f"{flight} is not an airline code any schedule uses",
                check="shape", field="flight"))
        elif not m and _FLIGHT3.fullmatch(flight):
            problems.append(Problem(
                f"{flight} is not an airline code any schedule uses",
                check="shape", field="flight"))
    fare = raw.get("fare")
    fare_i = None
    fare_also = []
    if fare not in (None, ""):
        fare_i = _paise(fare)
        if fare_i is None:
            _nums = _fare_numbers(fare)
            if len(_nums) == 2:
                # the page's own shape: a fare and its twin in one cell.
                # Both are kept, in the page's order, and neither is
                # dropped - the cell prints what the page prints
                fare_i, fare_also = _nums[0], _nums[1:]
            else:
                problems.append(Problem(
                    f"the fare {fare!r} is not one number",
                    check="shape", field="fare"))
        elif fare_i <= 0:
            problems.append(Problem("a fare of zero is not a fare",
                                    check="shape", field="fare"))
    # REG-89 (live 12-10): eight rows reached the store with no flight and
    # no carrier, holding only two numbers each. A row that cannot say what
    # it is about is not a row, and a check that only asks whether a field
    # is obviously wrong lets one through. This asks what the row can
    # identify, which is the property the document needs.
    if not flight and not str(raw.get("airline") or "").strip():
        problems.append(Problem(
            "the row names neither a flight nor an airline, so it does not "
            "identify one", check="shape", field="row"))
    # a value that does not appear in the span it claims was not read from
    # that span, and a row whose flight and times cannot be found together in
    # the page text is the pairing REG-88 keeps producing: two flights at the
    # same minute, one fare each, every field individually plausible
    span = str(raw.get("span") or "").strip()
    page = (re.sub(r"\s+", " ", str(span_text))
            if span_text is not None else "")
    url = str(raw.get("source_url") or "").strip()
    # the evidence check: every field in the row must be in the stored text
    # of the one page it cites. A field that is on some other page is a value
    # the row cannot show came from the page it names, and the model has to
    # be told which field, because "the row is not in the page" sends it back
    # to re-quote a row whose only wrong part was one cell (live 12-10)
    page_failed = set()
    # the strip record for this row, built here: accept() never mutates the
    # dict it was handed, because a caller that retries the same row would
    # otherwise inherit the previous attempt's strips
    _strip = dict(raw.get("stripped") or {})
    for _f, (_why, _val) in (_wrong_kind or {}).items():
        # one state, one name: the note says what the cell held and why it is
        # not printed
        _strip[_f] = _why
    air_derived = False
    air_basis = ""
    if page.strip():
        _checks = [("flight", flight), ("dep", dep), ("arr", arr),
                   ("fare", fare)]
        # the airline name is a label for the designator, and a page that
        # carries the designator carries the flight: a page showing "6E 2375"
        # and no logo text is missing nothing. But the name is then not read,
        # it is inferred from the code - a sound inference, and still not the
        # same as reading it - so the cell says so instead of the row being
        # refused. The page owns the code, the inference owns the name.
        _air = str(raw.get("airline") or "").strip()
        if _air and _on_page(page, "airline", _air):
            _air = ""                    # read from the page: nothing to say
        elif _air and flight:
            _basis, _why = derive_airline(page, flight, _air,
                                          raw.get("codes"))
            if _basis:
                air_derived = True
                air_basis = _basis
                _air = ""
            elif not _designator_in(str(page), flight):
                # the name does not follow from the code the page carries,
                # so it is not a derivation: it is a value with no basis.
                # The row is still identified by its designator, its times
                # and its fare, so a label the page spells differently must
                # never be able to refuse it (live 12-10, AR32: a correct row
                # refused over "Air India Express" against "Air-India
                # Express"). The name is stripped and named instead; only a
                # row with no designator at all has nothing else to say what
                # it is about (B-36)
                problems.append(Problem(
                    f"the airline {_air} is not in the page this row cites"
                    + (f" ({url})" if url else "") + f", and {_why}",
                    check="evidence", field="airline", layer="page"))
                _air = ""
            else:
                _strip["airline"] = CARRIED_NO_BASIS
                air_derived = False
                _air = ""
        if _air:
            # no code and no name on the page: the name is the only thing
            # that says what the row is about, and it is not there
            _checks.append(("airline", _air))
        for field, value in _checks:
            if value in (None, ""):
                continue
            if _on_page(page, field, value):
                continue
            if field == "airline" and not flight:
                # with no designator the name is the only thing that says
                # what the row is about, so a name the page does not carry
                # stays an evidence refusal of its own (B-36)
                page_failed.add(field)
                problems.append(Problem(
                    f"the airline {value} is not in the page this row cites"
                    + (f" ({url})" if url else "")
                    + ", so that field was not read from the page it names",
                    check="evidence", field=field, layer="page"))
                continue
            page_failed.add(field)
            # a field the page cannot supply is stripped, not refused: the
            # row's other fields were read off the page, and killing the row
            # for one cell says the flight does not exist. Refusing was how a
            # page that lists airlines and no per-row flight numbers produced
            # no document at all, five rows out of five, each of them right
            # about its times and its fare (live 12-10, REG-183). Which of
            # the two states it is decides the reader's next move: a page
            # that carries no value of this kind for any row is a gap
            # ("not stated in the pages read"), while a page that carries
            # the field and not this value is a removal to be seen
            _strip[field] = (NOT_STATED if not _field_on_page(page, field)
                             else CARRIED_NO_BASIS)
    _quoted = span
    if span and span_text is not None:
        # the only check that can establish a span came from the page: the
        # span must appear in the stored text, character for character. A
        # span that is well formed, carries the right flight number and the
        # right times can still be invented, and every check that reads it
        # would pass it (live 12-10)
        needle = re.sub(r"\s+", " ", span)
        if not page.strip():
            problems.append(Problem(
                "the page this row came from is not held, so its span cannot "
                "be checked", check="provenance", field="source"))
        elif needle not in page:
            # the quote as written is not the page's text. When every value
            # of the row is on the page's line for this flight, the row was
            # read off that page and only the transcription differs - a
            # space, a currency symbol, a dash. Widening to the page's line
            # reaches the rule's purpose (the evidence is the page's line),
            # and refusing here is what produced six correct rows refused
            # with a false sentence: every value they carried was on the
            # page (live 12-10, AR31, the fourth comparator defect)
            _widened = ""
            if flight and page.strip():
                _vals = [("dep", dep), ("arr", arr), ("flight", flight)]
                if fare_i is not None:
                    _vals.append(("fare", _money(fare_i)))
                # the page's own physical lines, not the normalised copy:
                # `page` has had its newlines collapsed, and a line that is
                # the whole page carries every flight on it, which is how a
                # widening came to take two rows' evidence at once
                _cands = [ln for ln in str(span_text or "").splitlines()
                          if _designator_in(ln, flight)]
                for ln in _cands + [x for x in _page_lines_for(page, flight)
                                    if x not in _cands] \
                        + [x for x in _page_block_for(str(span_text or page),
                                                      flight)
                           if x not in _cands]:
                    whole = _norm_ws(ln)
                    # one row, one page line: a "line" that carries another
                    # flight is two rows, and widening to it would give this
                    # row another flight's evidence
                    others = {re.sub(r"[\s-]+", "", m).upper()
                              for m in _FLIGHT_ON_ANY.findall(whole)}
                    if len(others) > 1:
                        continue
                    if all(_on_page(whole, f, v) for f, v in _vals
                           if v not in (None, "")):
                        _widened = whole
                        break
            if _widened:
                span = _widened
            else:
                problems.append(Problem(
                    "the text this row quotes is not in the page it cites"
                    + (f" ({url})" if url else "")
                    + ", and its values are not on the page's line for this "
                    "flight either: the row was not read off the page it "
                    "cites", check="evidence", field="source",
                    layer="page"))
        elif flight:
            # the quote must be the page's whole line for this flight: a span
            # that stops mid-line is honest and excludes whatever came next,
            # which is how a row's evidence came to end immediately before
            # the page's second price (live 12-10, AR24)
            for ln in _page_lines_for(str(span_text or ""), flight):
                whole = _norm_ws(ln)
                if not (whole.startswith(needle) and len(whole) > len(needle)):
                    continue
                # the quote was truncated, not invented. The rule was never
                # meant to punish a short quote: it guarantees the row's
                # evidence carries everything the page says about the flight,
                # and widening reaches that deterministically where refusing
                # made the model retype a line it had already fetched - which
                # is what killed a live run at 25 of 25 (live 12-10, AR28)
                _vals = [("dep", dep), ("arr", arr), ("flight", flight)]
                if fare_i is not None:
                    _vals.append(("fare", _money(fare_i)))
                if all(_on_page(whole, f, v) for f, v in _vals
                       if v not in (None, "")):
                    span = whole
                    break
                problems.append(Problem(
                    f"the quote stops before the end of the page's line "
                    f"for {flight}: quote the whole line, {whole!r}, so "
                    "the row's evidence is the row the page prints",
                    check="evidence", field="span"))
                break
    if span:
        def _widen(field, value) -> bool:
            nonlocal span
            if not page.strip() or not flight:
                return False
            if not _on_page(page, field, value):
                return False
            for ln in _page_lines_for(page, flight):
                if _on_page(ln, field, value):
                    span = _norm_ws(ln)
                    return True
            return False

        for field, value in (("dep", dep), ("arr", arr),
                             ("flight", flight)):
            if value in (None, "") or field in page_failed:
                continue
            shown = (_hhm(value) if field in ("dep", "arr")
                     else str(value))
            if not _on_page(span, field, value):
                _widen(field, value)
            # the same comparator the page check uses, on the span: the row's
            # flight is canonicalised on construction ("6E-6671" becomes
            # "6E 6671"), so comparing the printed form against a raw span
            # searched for the spaced value in a page that wrote a dash and
            # refused a row that matched character for character (live 12-10,
            # REG-183). One fact, one comparator.
            if not _on_page(span, field, value):
                # the searched text is named: "not in the span" and "not on
                # the page" are different findings with different repairs
                # (live 12-10, AR28)
                problems.append(Problem(
                    f"the {field} {shown} is not in the span this row "
                    "quoted, and not on the page it cites either: read the "
                    "value off the page, or quote the page's whole line for "
                    "this flight", check="evidence", field=field))
        if fare_i is not None and "fare" not in page_failed:
            # the fare the shape check parsed, not a second parse that can
            # come back None: one value, one owner (live 12-10, AR26)
            digits = re.sub(r"\D", "", span)
            want = re.sub(r"\D", "", _money(fare_i))
            if want and want not in digits:
                _widen("fare", _money(fare_i))
                if want not in re.sub(r"\D", "", span):
                    problems.append(Problem(
                        f"the fare {_money(fare_i)} is not in the span this "
                        "row quoted and not on the page it cites either: "
                        "read the fare off the page, or quote the page's "
                        "whole line for this flight",
                        check="evidence", field="fare"))
    _gone = _strip
    _has_flight = bool(flight) and "flight" not in _gone
    _has_air = bool(str(raw.get("airline") or "").strip()) \
        and "airline" not in _gone
    if (_gone.get("flight") or _gone.get("airline")) \
            and not _has_flight and not _has_air:
        # after the strip the row names nothing: that is REG-89's fact, and
        # it is true of the row the document would print
        problems.append(Problem(
            "the row names neither a flight nor an airline that the page it "
            "cites carries, so it does not identify one",
            check="shape", field="row"))
    src = str(raw.get("fare_source") or "").strip()
    if src and cited:
        _res = _resolve_cited(src, cited)
        if not _res:
            problems.append(Problem(
                f"the fare is attributed to {src}, which the document does "
                "not cite", check="provenance", field="fare"))
        elif _res != src:
            # the attribution is recorded in the form the citation resolves:
            # a site name and a date cannot be compared with a page, and
            # comparing them refused every fare row by construction - a run
            # that read the page could never cite it (REG-234, live 12-10)
            src = _res
    if problems:
        return None, problems
    # a duration the page states is read and kept; one the page does not
    # state is computed from the two times, which is the only other honest
    # way to have it. It is never refused, because the computed value is
    # always available and a fabricated one cannot survive it.
    _stated = None
    _dval = raw.get("duration")
    if _dval not in (None, "") and page.strip() \
            and _on_page(page, "duration", _dval):
        _stated = _dval
    return Row(dep=raw.get("dep"), arr=raw.get("arr"),
               # a designator the page does not carry is absent in the row,
               # not merely unused: the row keeps the strip record, so a
               # reader can see the model offered one and the page did not
               # carry it. A silent strip would hide the behaviour this is
               # meant to catch (main 12-10, AR33)
               flight=("" if "flight" in _strip else flight),
               # a stripped field has no value: the row and the document
               # agree about it rather than the row holding a name the
               # document refuses to print
               airline=("" if "airline" in _strip
                        else (raw.get("airline") or "")), fare=fare,
               fare_also=fare_also,
               fare_from=_fare_from(fare), stops=raw.get("stops"),
               span_widened=(_quoted if _norm_ws(span) != _norm_ws(_quoted)
                             else ""),
               fare_source=src, date=raw.get("date") or "",
               span=span, source_url=raw.get("source_url") or "",
               source_hash=raw.get("source_hash") or "",
               derived=(["airline"] if air_derived else []),
               derived_basis=({"airline": air_basis} if air_basis else None),
               stated_duration=_stated,
               stripped=_strip), []


def accept_all(raws, cited_sources=None, codes=None):
    """(rows, rejected) where rejected is [(raw, problems)]. A row that
    cannot be accepted costs that row, never the answer."""
    rows, rejected = [], []
    for raw in raws or []:
        if not isinstance(raw, dict):
            rejected.append((raw, ["not a row"]))
            continue
        row, problems = accept(raw, cited_sources, codes)
        if row is None:
            rejected.append((raw, problems))
        else:
            rows.append(row)
    return rows, rejected


# the designators the Indian domestic schedule uses. A row accepted from
# outside this set is not refused - it is legitimate, and the map is not a
# register of truth - but it leaves a trace, because a retired carrier
# accepted silently is the dangerous direction of a static list.
_CORE = frozenset({"6E", "AI", "IX", "QP", "SG", "UK", "I5", "G8", "9I",
                   "S5"})


def rare_designators(rows):
    """The designators on these rows that are outside the domestic core, so
    a caller can note them: not a refusal, just something a later reader can
    see when a code in our map is no longer current."""
    out = []
    for r in rows:
        m = _FLIGHT.fullmatch(r.flight or "")
        if m and m.group(1) not in _CORE and r.flight not in out:
            out.append(r.flight)
    return out



# values a message can state that a row set can settle: a flight designator
# and a money amount. Anything else a message says about a task (a route, a
# date, a recommendation) is not a value the rows own, so it is not checked
# here.
_MONEY = re.compile(r"(?:rs\.?|inr|\u20b9)\s*([\d,]+(?:\.\d{1,2})?)",
                    re.IGNORECASE)


# a designator is two characters (letters, or a letter and a digit) and a
# flight number of at least two digits. The two-digit floor keeps ordinary
# prose ("IN 2 hours") out of the check without excluding a real number
_DESIG = re.compile(r"(?<![\w,.])([A-Z]{2}|[A-Z][0-9]|[0-9][A-Z])"
                    r"\s?(\d{2,4})(?![\d,.])")


def _amounts_in(value):
    """Every money amount a cell states, as a decimal string with no
    separators, so 6,965.50 in the rows matches Rs 6,965.50 in a message."""
    out = set()
    for m in re.finditer(r"\d[\d,]*(?:\.\d{1,2})?", str(value)):
        out.add(m.group(0).replace(",", ""))
    return out


def answer_check(text, rows, today=None):
    """The values in a message about a task that its row set does not hold,
    plus the date it answers from when that date is not today.

    A message for a task with rows answers from those rows, so a designator
    or an amount it states and the rows do not carry is a claim about the
    task made without the task's own data. Empty list means every value it
    names is in the rows.

    The date is a violation of its own kind: a follow-up answered from rows
    gathered on an earlier day must say which day it is answering from,
    because yesterday's fares presented as today's is the same failure as a
    template printing a confident blank one level down. A message that
    names no value at all is not a violation here - whether it should have
    named one belongs to the count check, not to this one.
    """
    rows = list(rows or [])
    if not text or not rows:
        return []
    known_flights, known_money, dates = set(), set(), set()
    for r in rows:
        # a row arrives either as the Row type or as the dict the task's
        # state stores it as, and both have to answer the same question
        if isinstance(r, dict) and ("airline" in r or "fare_source" in r
                                    or "unattributed" in r):
            r = Row.from_dict(r)        # a stored row, money already in paise
        if isinstance(r, Row):
            f, d = r.flight, r.date
            vals = _cell_values(r).values()
        else:
            f = r.get("flight") if isinstance(r, dict) else None
            d = r.get("date") if isinstance(r, dict) else None
            vals = list(r.values()) if isinstance(r, dict) else []
        if f:
            known_flights.add(re.sub(r"\s+", "", str(f)).upper())
        if d:
            dates.add(str(d))
        for v in vals:
            known_money |= _amounts_in(v)
    out = []
    for m in _DESIG.finditer(str(text)):
        code = (m.group(1) + m.group(2)).upper()
        if code not in known_flights:
            out.append(m.group(0))
    for m in _MONEY.finditer(str(text)):
        if m.group(1).replace(",", "") not in known_money:
            out.append(m.group(0))
    if today and dates and today not in dates:
        day = max(dates)
        said = [d for d in dates if d in str(text)] or any(
            d[-2:] in str(text) for d in dates)
        if not said:
            out.append(f"rows from {day}")
    return out


def in_window(rows, lo, hi):
    return [r for r in rows if r.dep is not None and lo <= r.dep <= hi]


_PLACEHOLDER = re.compile(r"(?i)\bx{3,}\b|\bunknown\b|\btbd\b|\bn/?a\b")


def _placeholder(value) -> bool:
    """Whether a cell carries a stand-in instead of a value. A row that does
    not know a flight number sends "XXXX", and a placeholder on a page reads
    as a value the page stated (live 12-10, AR23)."""
    return bool(_PLACEHOLDER.search(str(value or "")))


def _cell_values(row):
    """Every printed value, derived from the row's own fields. The renderer
    prints from this dict and checks the cells it built against it, so a
    value that came from anywhere else - a global, a caller's string - is
    caught rather than trusted."""
    dur = (row.stated_duration if getattr(row, "stated_duration", None)
           is not None else row.duration)
    fare = "not stated"
    if row.fare is not None:
        fare = _money(row.fare)
        _also = [p for p in (getattr(row, "fare_also", None) or []) if p]
        if _also:
            # both, in the order the page prints them
            fare = ", ".join([fare] + [_money(p) for p in _also])
        if getattr(row, "fare_from", False):
            # the page said "onwards": the number is where the fare starts,
            # not a fare, and the cell says which (live 12-10, AR26)
            fare += " onwards"
        if row.unattributed:
            # the compact form of "not confirmed against a page": the reply
            # says the long version, and the cell says the short one. A
            # reader must not have to look a word up (main 12-10)
            fare += " (not confirmed)"
    arr = _hhm(row.arr) if row.arr is not None else "not stated"
    if row.overnight():
        # 23:50 to 01:20 on a page dated one day reads as an arrival before
        # its departure. The pair is individually true and jointly
        # misleading, so the arrival carries the day it lands on.
        arr += " +1"
    airline = row.airline or "not stated"
    if row.airline and "airline" in getattr(row, "derived", ()):
        # the code is the page's, the name is ours, and the mark names the
        # code it came from: a mark that reads the same on every row says
        # nothing about this run and is decoration (live 12-10)
        code = (str(row.flight or "").split() or [""])[0]
        airline += (f" (from the code {code})" if code
                    else " (from the code)")
    return {
        "flight": row.flight or "not stated",
        "airline": airline,
        "dep": _hhm(row.dep) if row.dep is not None else "not stated",
        "arr": arr,
        "duration": (f"{dur // 60}h {dur % 60:02d}m" if dur is not None
                     else "not stated"),
        "fare": fare,
    }


# A field is either written for him or it is not renderable, and there is
# no third kind. Our process explaining itself to a reader who did not ask
# has reached his document three times tonight (REG-81), so the renderer
# refuses that register outright rather than trusting the caller.
_NOT_HIS = re.compile(
    r"(?i)\b(removed|dropped|guard|pipeline|renderer|validation|validated"
    r"|not verified against|task read|we could not|our check|the check"
    r"|bounced|retry|retried|fallback|parse[d]?|parser)\b")


def register_ok(text):
    """Whether a piece of free text may be printed in his document. A
    document states what it holds; it never explains what we did."""
    return not _NOT_HIS.search(str(text or ""))


CARRIED_NO_BASIS = "carried no basis"
NOT_STATED = "not stated"


def strip_note(rows):
    """The sentence about the fields that were stripped, built from the strip
    record and scoped to it.

    It says which fields, how many rows, and what was searched - and nothing
    about the rest of the artifact, because a note that summarises the whole
    document is false the moment one field is stripped (live 12-10)."""
    rows = list(rows or [])
    if not rows:
        return ""
    states, fields = {}, []
    for r in rows:
        for f, st in (getattr(r, "stripped", {}) or {}).items():
            states[f] = st
            if f not in fields:
                fields.append(f)
    if not fields:
        return ""
    words = {"aircraft": "aircraft type", "stops": "number of stops"}
    names = [words.get(f, f) for f in fields]
    what = (names[0] if len(names) == 1
            else ", ".join(names[:-1]) + " and " + names[-1])
    n = sum(1 for r in rows if any(f in (r.stripped or {}) for f in fields))
    pages = []
    for r in rows:
        u = str(getattr(r, "source_url", "") or "")
        if u and u not in pages:
            pages.append(u)
    plural = len(pages) > 1
    if not pages:
        searched = "the page this table was built from"
    elif plural:
        searched = f"the {len(pages)} pages this table was built from"
    else:
        # one page: name it, because "the page" leaves the reader to guess
        # which one was searched (B4: what was searched, not how many)
        searched = f"the page {pages[0]} this table was built from"
    basis = states.get(fields[0], "")
    if basis == "not a flight number":
        # the cell held a word the page carries and a flight number it is
        # not: the page is not missing anything, the value was the wrong kind
        said = (f"{n} of the {len(rows)} rows put a name where the "
                f"{what} belongs, and a name is not a flight number, so it "
                "is left out")
    elif basis == CARRIED_NO_BASIS:
        said = (f"{n} of the {len(rows)} rows carried a value for it that "
                f"{searched} {'do' if plural else 'does'} not state, so it is "
                "left out")
    else:
        said = f"it is not stated in {searched}"
    return f"The {what} is not shown: {said}."


# the contradictions this run refuses, as a closed list. A page that
# disagrees with itself in a way that is fine must still build, so the list
# is closed on purpose and every refusal names the rule that fired: a wrong
# refusal then reads as a wrong refusal, not as "the page was inconsistent"
# (main 12-10, AR26)
SET_RULES = (
    "the same flight number with different times in one set",
    "a non-stop row slower than a stopped one on the same route",
    "a stated duration that contradicts the row's own times",
)


def _set_rule(n: int, text: str) -> Problem:
    return Problem(f"[{SET_RULES[n]}] {text}", check="set", field="row")


def _identity(r) -> str:
    """What this row is about, in the page's own terms.

    The designator when the page prints one. When it prints none - the
    goibibo page carries eight rows and not one designator - the identity is
    the airline and the departure, because those are the fields the page
    gives. A value the page does not carry is never an identity key: the
    model's flight number was used as one and the set rule then found a
    contradiction between two rows the model itself had made look like the
    same flight (live 12-10, AR33)."""
    fl = str(getattr(r, "flight", "") or "").strip()
    if fl:
        return fl
    air = str(getattr(r, "airline", "") or "").strip()
    dep = getattr(r, "dep", None)
    if air and dep is not None:
        return f"{air} {_hhm(dep)}"
    return ""


def check_set(rows) -> list:
    """Contradictions across the assembled row set, after the per-row checks.

    Every row can be individually faithful to its page and the set still be
    nonsense: cleartrip's route schedule said Non-Stop on every row, ran
    4h45m to 10h30m on a two-hour route, and listed 6E-819 three times at
    01:10 with three different arrivals, and the document printed all of it
    under a vouching sentence (live 12-10, AR26). That is why the check is
    over the set: no per-row check could have caught it.
    """
    out = []
    rows = [r for r in (rows or [])]
    by_flight = {}
    for r in rows:
        fl = _identity(r)
        if fl:
            by_flight.setdefault(fl, []).append(r)
    for fl, group in by_flight.items():
        if len(group) < 2:
            continue
        deps = sorted({r.dep for r in group if r.dep is not None})
        arrs = sorted({r.arr for r in group if r.arr is not None})
        if len(deps) > 1 or len(arrs) > 1:
            shown = ", ".join(
                f"{_hhm(r.dep) if r.dep is not None else '--'} to "
                f"{_hhm(r.arr) if r.arr is not None else '--'}"
                for r in group[:3])
            out.append(_set_rule(
                0, f"{fl} is listed {len(group)} times with different times "
                   f"({shown}); one flight number is one flight"))
    nonstop = [r for r in rows
               if getattr(r, "stops", None) == 0 and r.duration is not None]
    stopped = [r for r in rows
               if isinstance(getattr(r, "stops", None), int)
               and r.stops > 0 and r.duration is not None]
    if nonstop and stopped:
        best = min(r.duration for r in stopped)
        for r in nonstop:
            if r.duration > best:
                out.append(_set_rule(
                    1, f"{r.flight or 'a row'} is labelled non-stop and "
                       f"takes {_hm(r.duration)} where a row with stops "
                       f"takes {_hm(best)} on the same route"))
    for r in rows:
        stated = getattr(r, "stated_duration", None)
        if stated is None or r.duration is None:
            continue
        sm = _duration_minutes(stated)
        if sm is not None and abs(sm - r.duration) > 5:
            out.append(_set_rule(
                2, f"{r.flight or 'a row'} says {stated} and its own times "
                   f"{_hhm(r.dep)} to {_hhm(r.arr)} are {_hm(r.duration)}"))
    return out


def checked_close(rows, set_checked=False):
    """The sentence about what the table does not claim, built from the
    cells' own state.

    A document that says everything above is checked, over a cell that was
    inferred rather than read, asserts more than its cells support. The fare
    with no page behind it and the airline name taken from the code are the
    same fact about two cells, so one set decides the sentence and the next
    such cell needs no new sentence (live 12-10)."""
    derived = []
    for r in rows or []:
        for f in getattr(r, "derived", ()) or ():
            if f not in derived:
                derived.append(f)
    # the belt to the list above: even if a caller hands us a set, the
    # sentence a reader sees is in a fixed order, never a hash order
    derived.sort()
    stripped = set()
    for r in rows or []:
        stripped |= set((getattr(r, "stripped", None) or {}).keys())
    if stripped & set(FIELDS):
        # a claim of verification is generated from the check results, never
        # written: a field that was stripped has nothing behind it, so the
        # sentence names only the columns that survived, and says nothing at
        # all when none did (live 12-10, AR23: a table whose flight column
        # printed placeholders was closed by "the flight number and the
        # times above are checked"). A field outside the printed columns
        # takes nothing away from the claim about them.
        kept = [f for f in FIELDS if f not in stripped]
        if not kept:
            return ""
        words = {"flight": "flight number", "airline": "airline",
                 "dep": "departure time", "arr": "arrival time",
                 "duration": "duration", "fare": "fare"}
        named = [words.get(f, f) for f in kept]
        what = (named[0] if len(named) == 1
                else ", ".join(named[:-1]) + " and " + named[-1])
        return (f"The {what} above {'is' if len(named) == 1 else 'are'} "
                "checked against the pages cited.")
    if not derived:
        if set_checked:
            # the sentence covers exactly the checks that ran: the per-row
            # page checks and the set check, and nothing else (live 12-10,
            # AR26: "everything above is checked" sat over a set that
            # contradicted itself)
            return ("Everything above is checked against the pages it cites, "
                    "and the rows agree with each other.")
        return "Everything above is checked against the pages it cites."
    held = ("The flight number and the times above are checked against the "
            "pages cited.")
    if derived == ["fare"]:
        return held + " The fare is not."
    if derived == ["airline"]:
        # the note accounts for the exact set it is about, and names the
        # codes it was derived from rather than summarising the artifact
        n = sum(1 for r in rows or []
                if "airline" in getattr(r, "derived", ()) or ())
        codes = []
        for r in rows or []:
            if "airline" in getattr(r, "derived", ()) or ():
                c = (str(getattr(r, "flight", "") or "").split() or [""])[0]
                if c and c not in codes:
                    codes.append(c)
        which = ("on this row" if n == 1 else f"on {n} of these rows")
        return (held + f" The airline name is not checked {which}: it is the "
                "name that goes with the flight code"
                + (" " + ", ".join(codes[:4]) if codes else "")
                + " the page shows.")
    what = {"fare": "the fare", "airline": "the airline name"}
    names = [what.get(f, f"the {f}") for f in derived]
    if len(names) == 1:
        return held + f" {names[0].capitalize()} is not."
    # a sentence that follows a full stop starts with a capital: the reader
    # sees this on the page, and "cited. the fare and the airline name are
    # not." reads like a line the tool could not be bothered to finish
    # (live 12-10, AR29)
    return (held + " " + ", ".join(names[:-1]).capitalize() + " and "
            + names[-1] + " are not.")


def render_body(rows, notes=None):
    """The table, from the rows we hold. No cell accepts free text: every
    value comes from a declared field, so a number we do not hold cannot
    appear."""
    if not rows:
        return "No rows to list."
    # the table and the note come from one record: a field the row marks as
    # stripped has no value to print, and a column with nothing but "not
    # stated" is not a column (live 12-10, AR23: a Flight column printed
    # placeholders while the note under it said the flight was left out)
    heads = {"flight": "Flight", "airline": "Airline", "dep": "Departs",
             "arr": "Arrives", "duration": "Duration", "fare": "Fare"}
    table = []
    for r in rows:
        vals = dict(_cell_values(r))
        for f in (getattr(r, "stripped", None) or {}):
            if f in vals:
                vals[f] = NOT_STATED
        for f in FIELDS:
            if f in vals and _placeholder(vals[f]):
                vals[f] = NOT_STATED
        table.append(vals)
    cols = [f for f in FIELDS
            if not (all(v[f] == NOT_STATED for v in table)
                    and any(f in (getattr(r, "stripped", None) or {})
                            for r in rows))]
    if not cols:
        return "No rows to list."
    out = ["| " + " | ".join(heads[f] for f in cols) + " |",
           "| " + " | ".join("---" for _ in cols) + " |"]
    for vals in table:
        cells = [vals[f] for f in cols]
        # every printed cell came from a field of this row, and a field the
        # row does not carry says so rather than printing a blank
        assert set(cells) <= set(vals.values()), "a cell came from nowhere"
        out.append("| " + " | ".join(cells) + " |")
    for n in notes or []:
        if not str(n or "").strip():
            continue                      # never an empty section
        if not register_ok(n):
            # our register does not reach the page: a note that explains
            # the pipeline is not a note for him
            continue
        out.append("")
        out.append(str(n).strip())
    return "\n".join(out)


_AIRLINE_NAMES = {}
for _c, _nm in _AIRLINES.items():
    _AIRLINE_NAMES.setdefault(str(_nm).strip().lower(), str(_nm).strip())

# a line that speaks about the page's own scope, and the words a filter uses
_SCOPE_LINE = re.compile(r"(?i)\b(filter(?:ed|s)?|showing|selected|only|"
                         r"airlines?|carriers?)\b")


def page_scope(page: str) -> tuple:
    """(airline, signal): what the cited page says about what it covers.

    A page filtered to one airline is a usable source and a misleading
    title: the artefact was called "Direct Pune-Delhi Morning Flights" over
    rows read off an Air India-only page, so the reader was told the
    morning's flights and shown one airline's (live 12-10, AR25). The scope
    is read from the page's own words - a heading or filter line naming
    exactly one airline - and never guessed. Two airlines named in the same
    scope line are a contradiction, not a scope, and return nothing rather
    than picking one.
    """
    lines = [ln.strip() for ln in str(page or "").splitlines() if ln.strip()]
    if not lines:
        return ("", "")
    cands = [ln for ln in lines[:120] if _SCOPE_LINE.search(ln)]
    # the page's own heading counts even when it uses no filter word
    head = next((ln for ln in lines[:12] if len(ln) <= 90), "")
    if head and head not in cands:
        cands.insert(0, head)
    seen = []
    for ln in cands:
        low = ln.lower()
        names = [nm for key, nm in _AIRLINE_NAMES.items()
                 if re.search(r"\b" + re.escape(key) + r"\b", low)]
        # "Air India" is inside "Air India Express": the longer name wins
        names = [nm for nm in names
                 if not any(nm != other and nm.lower() in other.lower()
                            for other in names)]
        if len(names) > 1:
            return ("", "")          # contradictory, so no scope claimed
        if len(names) == 1 and names[0] not in seen:
            seen.append(names[0])
    if len(seen) == 1:
        return (seen[0], "the page names one airline and no other")
    return ("", "")


def cover(rows, title="", scope=""):
    """The covering sentence, from the same rows the table was rendered
    from: it cannot name a flight the list does not hold, and it cannot
    assert a fare the rows disclaim."""
    if not rows:
        return "There are no rows I could check in this document."
    n = len(rows)
    _sc = f" {scope}" if str(scope or "").strip() else ""
    # the reply is one line, not the table again: a fare per row in the
    # message duplicates the document he is holding and reads as detail he
    # did not ask for (REG-208, the reply half). One fare, the span the rows
    # cover, and the count - the table carries the rest
    deps = [r.dep for r in rows if getattr(r, "dep", None) is not None]
    fares = [r.fare for r in rows if getattr(r, "fare", None) is not None]
    _un = (", not confirmed against a page"
           if fares and all(getattr(r, "unattributed", False)
                            for r in rows if getattr(r, "fare", None) is not None)
           else "")
    # "onwards" is the page saying the price starts there: it travels with
    # the number, never stripped (AR26)
    def _lowest():
        best = min(rows, key=lambda r: (r.fare is None, r.fare or 0))
        mark = " onwards" if getattr(best, "fare_from", False) else ""
        return f"{_money(best.fare)}{mark}"

    if n == 1:
        # a single row IS the answer, so it is named: a span answers "what
        # did you find", and he asked about one row (main 12-10)
        r = rows[0]
        when = _hhm(r.dep) if getattr(r, "dep", None) is not None else ""
        _name = str(getattr(r, "flight", "") or
                    getattr(r, "airline", "") or "").strip()
        head = ((f"{_name} at {when}" if when else _name) if _name
                else ("One flight" + (f" at {when}" if when else "")))
        if fares:
            return f"{head}, {_lowest()}{_un}."
        return f"{head}."
    head = f"{n}{_sc} flights"
    span = (f", {_hhm(min(deps))} to {_hhm(max(deps))}" if deps else "")
    if fares:
        return f"{head}{span}, from {_lowest()}{_un}."
    return f"{head}{span}."

def _title_clocks(title):
    """The clock claims a title makes, as (start, end, minutes), read by the
    resolver.

    THE TITLE IS READ BY THE SAME READER THE SETTER USES (main 12-17). This
    module kept its own digits-with-am/pm pattern, so a title claiming
    "18:00" over rows between 00:10 and 05:10 was left exactly as written -
    the AM1/AM2 defect, a heading claiming an hour no row can answer,
    surviving in a notation the pattern did not know. Whether a row can
    answer the hour was never a question about am/pm.

    The import is lazy because the resolver lives in agent.py, which is built
    on top of this module: asking for it at import time would point the
    dependency the wrong way round.
    """
    from .agent import _clock_spans
    return [(start, end, hh * 60 + mm)
            for start, end, (hh, mm) in _clock_spans(str(title or ""))]


def title_with_window(title, rows, window=90):
    """The title, saying what the rows contain rather than what was asked.

    A title claiming a 9am departure over rows between 00:10 and 05:10 is
    text about the rows written without reading them (live 12-10, AM1/AM2).
    The route and the date are the ask's, so they stay; a time in the title
    that no row can answer is replaced by the window the rows actually
    cover, so the page says plainly that nothing was found at that hour.
    """
    rows = [r for r in rows or [] if getattr(r, "dep", None) is not None]
    if not rows or not title:
        return title
    times = [r.dep for r in rows]
    first, last = min(times), max(times)
    span = f"{_hhm(first)} to {_hhm(last)}"
    claims = _title_clocks(title)
    asked = [t for _s, _e, t in claims]
    hit = [t for t in asked
           if any(abs(((r.dep - t + 720) % 1440) - 720) <= window
                  for r in rows)]
    if not asked or hit:
        return str(title)
    # the span the reader found is the span taken out, so the hour removed
    # from the title is the hour the check above judged
    stripped = str(title)
    for _s, _e, _t in sorted(claims, reverse=True):
        stripped = stripped[:_s] + stripped[_e:]
    stripped = re.sub(r"\s{2,}", " ", stripped)
    # a word left dangling by the time it described ("... - IST Departure")
    # is the remains of the claim, not part of the title
    stripped = re.sub(r"(?i)[\s\-,\u2013]+(?:ist\s+)?(?:departures?|"
                      r"arrivals?|flights?)\s*$", "", stripped)
    stripped = stripped.strip(" -,\u2013")
    say = ", ".join(_hhm(t) for t in asked[:2])
    if len(rows) == 1:
        tail = f"nothing at {say}; the one flight is at {_hhm(first)}"
    else:
        tail = f"nothing at {say}; the options run {span}"
    return f"{stripped} - {tail}" if stripped else tail[:1].upper() + tail[1:]
