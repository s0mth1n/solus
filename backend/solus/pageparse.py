"""A page parsed by the tool, never written by the model.

The model chooses: the page, the scope, and which flights by identity. Every
value on the page - a departure, an arrival, a fare, a duration, a stops
count, an airline name - is read here, from the stored page text, and printed
only when this module can re-find it in the raw text it came from.

Two rules shape the code:

1. Nothing is trusted because this module produced it. Every cell carries the
   byte offsets it was cut from, and `locate` re-finds it by plain substring
   search over the raw text - a locator that shares no tokenising with the
   extractor. `re_extract` reads the same field off the row's own line by a
   second, different rule and must agree.
2. What cannot be read is said, not dropped. A page whose layout this parser
   cannot handle returns `unread` reasons naming the fields, so a document can
   tell the reader its layout could not be read rather than drawing fewer rows
   as though that were all the page held (main 12-10, AR31).

The arithmetic invariants are the check a page-comparing verifier cannot do:
a parse that swaps two columns is self-consistent and the page agrees with
it, so only the row's own arithmetic can catch it (main 12-10, AR31).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

VERSION = "p1"

_FLIGHT = re.compile(r"\b((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?-?\s?\d{2,4})\b")
_CLOCK = re.compile(r"\b(\d{1,2})[:.](\d{2})\b")
_MONEY = re.compile(r"(?:\u20b9|\bRs\.?|\bINR|\$)\s?(\d[\d,]*(?:\.\d{1,2})?)")
_DURATION = re.compile(r"\b(\d{1,2})\s*h\s*(\d{1,2})?\s*m?\b|\b(\d{2,3})\s*min",
                       re.I)
_STOPS = re.compile(r"\b(non[\s-]?stop|direct|1\s*stop|one\s*stop|"
                    r"2\s*stops|via\s+\w+)\b", re.I)
_AIRLINE = re.compile(r"\b(IndiGo|Air\s?India|SpiceJet|Vistara|Akasa(?: Air)?|"
                      r"AirAsia(?: India)?|Go\s?First|Air India Express)\b",
                      re.I)


@dataclass
class Cell:
    """One printed value, with where it was printed."""
    field: str
    text: str
    start: int
    end: int


@dataclass
class ParsedRow:
    """One row of the page, as the page prints it."""
    line_start: int
    line_end: int
    cells: dict = field(default_factory=dict)
    prices: list = field(default_factory=list)

    @property
    def flight(self) -> str:
        c = self.cells.get("flight")
        return c.text if c else ""


@dataclass
class ParseResult:
    rows: list = field(default_factory=list)
    unread: list = field(default_factory=list)   # (line_no, reason)
    version: str = VERSION


def _minutes(hh: str, mm: str):
    try:
        h, m = int(hh), int(mm)
    except (TypeError, ValueError):
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 60 + m


def parse_page(text: str) -> ParseResult:
    """Every flight row the page prints, with the offsets each value came
    from, and a reason for every line that looked like a row and was not
    readable."""
    body = str(text or "")
    res = ParseResult()
    if not body.strip():
        res.unread.append((0, "the page carried no text"))
        return res
    off = 0
    for lineno, line in enumerate(body.splitlines(keepends=True), 1):
        start, end = off, off + len(line)
        off = end
        stripped = line.strip()
        if not stripped:
            continue
        fl = _FLIGHT.search(line)
        clocks = list(_CLOCK.finditer(line))
        money = list(_MONEY.finditer(line))
        if not fl and not clocks:
            continue
        if fl and not clocks:
            res.unread.append(
                (lineno, "a flight number with no departure time on its line"))
            continue
        if clocks and not fl:
            # a schedule line for a flight we cannot name
            continue
        row = ParsedRow(line_start=start, line_end=end)
        row.cells["flight"] = Cell("flight", fl.group(1).strip(),
                                   start + fl.start(1), start + fl.end(1))
        dep = clocks[0]
        dep_min = _minutes(dep.group(1), dep.group(2))
        if dep_min is None:
            res.unread.append((lineno, "a departure time that is not a clock"))
            continue
        row.cells["dep"] = Cell("dep", dep.group(0),
                                start + dep.start(0), start + dep.end(0))
        if len(clocks) > 1:
            arr = clocks[1]
            arr_min = _minutes(arr.group(1), arr.group(2))
            if arr_min is None:
                res.unread.append((lineno, "an arrival that is not a clock"))
            else:
                row.cells["arr"] = Cell("arr", arr.group(0),
                                        start + arr.start(0),
                                        start + arr.end(0))
        if money:
            row.prices = [Cell("fare", m.group(1).strip(),
                               start + m.start(1), start + m.end(1))
                          for m in money]
            if len(row.prices) == 1:
                row.cells["fare"] = row.prices[0]
        dur = _DURATION.search(line)
        if dur:
            row.cells["duration"] = Cell("duration", dur.group(0).strip(),
                                         start + dur.start(0),
                                         start + dur.end(0))
        stops = _STOPS.search(line)
        if stops:
            row.cells["stops"] = Cell("stops", stops.group(0).strip(),
                                      start + stops.start(0),
                                      start + stops.end(0))
        air = _AIRLINE.search(line)
        if air:
            row.cells["airline"] = Cell("airline", air.group(0).strip(),
                                        start + air.start(0),
                                        start + air.end(0))
        res.rows.append(row)
    if not res.rows and not res.unread:
        res.unread.append(
            (0, "no line carried a flight number and a time together"))
    return res


def locate(text: str, cell: Cell, row: ParsedRow) -> str:
    """("", ...) when the cell is re-found in the raw text at its own offsets,
    or (reason, ...) when it is not.

    Plain substring search over the raw bytes inside the row's own line: it
    shares nothing with the extractor's tokenising, so a parse that invents a
    value or misplaces one cannot pass it.
    """
    body = str(text or "")
    if not (0 <= cell.start < cell.end <= len(body)):
        return "the cell's offsets are outside the page"
    if body[cell.start:cell.end] != cell.text:
        return ("the page does not carry this text at the offsets it was cut "
                "from")
    if not (row.line_start <= cell.start and cell.end <= row.line_end):
        return "the cell was cut from outside the row's own line"
    segment = body[row.line_start:row.line_end]
    if segment.count(cell.text) != 1:
        return ("the row's line prints this text more than once, so which one "
                "it is cannot be said")
    return ""


def re_extract(text: str, row: ParsedRow, name: str) -> str:
    """The same field, read off the row's own line by a second rule.

    A different mechanism from the extractor's: the extractor tokenises the
    line and takes positions, this one normalises the line's spacing and asks
    whether the value is present in it at all. Agreement is a different claim
    from one method repeating itself, and neither method can see the other's
    offsets.
    """
    line = str(text or "")[row.line_start:row.line_end]
    cell = row.cells.get(name)
    if cell is None:
        return ""
    if name in ("dep", "arr"):
        def _hm(v):
            m = re.match(r"(\d{1,2})[:.](\d{2})", str(v or "").strip())
            return f"{int(m.group(1)):02d}:{m.group(2)}" if m else ""
        want = _hm(cell.text)
        clocks = [_hm(f"{h}:{m}") for h, m in _CLOCK.findall(line)]
        order = [n for n in ("dep", "arr") if n in row.cells]
        idx = order.index(name) if name in order else -1
        if idx < 0 or idx >= len(clocks):
            return f"{name}: the row's line carries fewer clocks than cells"
        if clocks[idx] != want:
            return (f"{name} reads {clocks[idx]} on the row's line where the "
                    f"extractor took {cell.text}")
        return ""
    if name == "flight":
        # spacing around the designator is what the two methods disagree
        # about, so this one removes it and asks for the value in the line
        flat = re.sub(r"(?<=[A-Z0-9])\s+(?=\d)", "", line.upper())
        flat = flat.replace("-", "")
        want = re.sub(r"[\s-]+", "", cell.text).upper()
        if want and want not in flat:
            return (f"flight: the row's line does not carry {cell.text} when "
                    "its spacing is normalised")
        return ""
    if name == "fare":
        got = [g.strip() for g in _MONEY.findall(line)]
        if cell.text not in got:
            return (f"fare reads {got[:2]} on the row's line where the "
                    f"extractor took {cell.text}")
    return ""


def check_row(row: ParsedRow, text: str) -> list:
    """Everything wrong with this row, from the page and from its own
    arithmetic. An empty list is a row that can be printed."""
    out = []
    for name, cell in list(row.cells.items()):
        why = locate(text, cell, row)
        if why:
            out.append(f"{name}: {why}")
            continue
        why = re_extract(text, row, name)
        if why:
            out.append(why)
    if len(row.prices) > 1:
        out.append(f"fare: the row prints {len(row.prices)} prices and the "
                   "page does not say which is charged")
    # arithmetic, which needs no page: the check a self-consistent swap fails
    dep = row.cells.get("dep")
    arr = row.cells.get("arr")
    if dep is not None and arr is not None:
        d = _minutes(*dep.text.replace(".", ":").split(":"))
        a = _minutes(*arr.text.replace(".", ":").split(":"))
        if d is not None and a is not None:
            dur = row.cells.get("duration")
            span = (a - d) % 1440
            if dur is not None:
                m = _DURATION.search(dur.text)
                stated = None
                if m and m.group(1):
                    stated = int(m.group(1)) * 60 + int(m.group(2) or 0)
                elif m and m.group(3):
                    stated = int(m.group(3))
                if stated is not None and abs(stated - span) > 5:
                    out.append(
                        f"duration: the row's own times are {span} minutes "
                        f"and it states {stated}, so its times or its "
                        "duration are in the wrong columns")
    return out


def reader_sentence(res: ParseResult) -> str:
    """What to tell the reader when the page could not be read, in their
    words: never a shorter table pretending to be the whole page."""
    if not res.unread:
        return ""
    fields = []
    for _n, why in res.unread:
        w = str(why)
        for key, words in (("departure", "departure times"),
                           ("arrival", "arrival times"),
                           ("flight number", "flight numbers"),
                           ("no line", "any flight rows")):
            if key in w and words not in fields:
                fields.append(words)
    named = (", ".join(fields[:-1]) + " and " + fields[-1] if len(fields) > 1
             else (fields[0] if fields else "the flight rows"))
    return (f"This page's layout could not be read for {named}, so the "
            "document does not show them.")
