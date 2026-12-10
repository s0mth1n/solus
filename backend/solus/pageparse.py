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
from html import unescape as html_unescape

VERSION = "p1"

_FLIGHT = re.compile(r"\b((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?-?\s?\d{2,4})\b")
_CLOCK = re.compile(r"\b(\d{1,2})[:.](\d{2})\b")
_MONEY = re.compile(r"(?:\u20b9|\bRs\.?|\bINR|\$)\s?(\d[\d,]*(?:\.\d{1,2})?)")
# "2h 5m", "2.1h" and "125 min" are all durations a page prints, and reading
# "2.1h" as "1h" made a correct row fail its own arithmetic (AR31 stage 2)
_DURATION = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*h(?:\s*(\d{1,2})\s*m?)?\b"
                       r"|\b(\d{2,3})\s*min", re.I)
_STOPS = re.compile(r"\b(non[\s-]?stop|direct|1\s*stop|one\s*stop|"
                    r"2\s*stops|via\s+\w+)\b", re.I)
_AIRLINE = re.compile(r"\b(IndiGo|Air\s?India\s?Express|Air\s?India|SpiceJet|"
                      r"Vistara|Akasa(?: Air)?|AirAsia(?: India)?|"
                      r"Go\s?First)\b", re.I)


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
    pair: list = field(default_factory=list)     # the row's second price

    @property
    def flight(self) -> str:
        c = self.cells.get("flight")
        return c.text if c else ""


@dataclass
class ParseResult:
    rows: list = field(default_factory=list)
    unread: list = field(default_factory=list)   # (line_no, reason)
    loose: list = field(default_factory=list)    # (line_no, flight): not rows
    # (line_no, flight, reason) for a designator the page prints times around
    # and nothing on the page says which side holds its own: refused and
    # recorded, never guessed. Kept apart from `unread` on purpose - a page
    # that read every row must not also claim it could not be read (main
    # 12-10, AR32)
    ambiguous: list = field(default_factory=list)
    # the page's own claim about how many flights it holds, kept as the
    # page's figure and the page's words, never merged with the count of
    # rows read: "23 flights found" is a string the site prints, not a
    # measurement, and subtracting the rows from it would be a number
    # nothing stands behind (main 12-10, AR32)
    claimed: int = None
    claimed_text: str = ""
    repeats: list = field(default_factory=list)  # flights the page lists twice
    version: str = VERSION


def _trimmed(body: str, base: int, m, name: str) -> Cell:
    """A cell cut from the raw text with its whitespace trimmed and its
    offsets moved with it: the offsets are the whole point, and a stripped
    text beside untrimmed offsets re-finds nothing."""
    raw = m.group(0)
    lead = len(raw) - len(raw.lstrip())
    trail = len(raw) - len(raw.rstrip())
    start = base + m.start(0) + lead
    end = base + m.end(0) - trail
    return Cell(name, body[start:end], start, end)


def _stated_minutes(text: str):
    """The duration a page printed, in minutes, decimals included."""
    m = _DURATION.search(str(text or ""))
    if not m:
        return None
    if m.group(1):
        hours = float(m.group(1))
        return int(round(hours * 60)) + (int(m.group(2)) if m.group(2) else 0)
    if m.group(3):
        return int(m.group(3))
    return None


def _minutes(hh: str, mm: str):
    try:
        h, m = int(hh), int(mm)
    except (TypeError, ValueError):
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 60 + m


_BLOCK = ("p|div|li|ul|ol|tr|td|th|table|thead|tbody|h[1-6]|section|"
          "article|header|footer|nav|br|hr|dd|dt|dl|option|label|form|"
          "figure|figcaption|blockquote|pre|main|aside|time|span")


def page_text(html: str) -> str:
    """The page's text in the shape a browser gives for it.

    `document.body.innerText` is the definition this follows: one line per
    block the page lays out, no tags, no scripts, no comments, and nothing
    from the head. It is the same text the browser route hands over, so both
    routes produce one text source (main 12-10, AR31 stage 2).

    Nothing is flattened. Collapsing every run of whitespace into one space
    is what turned a page of 495 lines into a single string, and a row that
    cannot be told from its neighbour cannot be checked, segmented or read
    (main 12-10).
    """
    body = str(html or "")
    body = re.sub(r"(?is)<!--.*?-->", " ", body)
    body = re.sub(r"(?is)<(script|style|noscript|head)\b[^>]*>.*?</\1\s*>",
                  " ", body)
    body = re.sub(r"(?is)<head\b[^>]*/?>", " ", body)
    # a block boundary is a line break; an inline tag is not
    body = re.sub(r"(?is)</?(?:" + _BLOCK + r")\b[^>]*>", "\n", body)
    body = re.sub(r"(?s)<[^>]+>", "", body)
    body = html_unescape(body)
    out = []
    for ln in body.splitlines():
        # innerText's own rule: runs of spaces inside a line are one space,
        # and the line breaks stay
        ln = " ".join(ln.split())
        if ln:
            out.append(ln)
    return "\n".join(out)


_JOIN = re.compile(r"\s*[,\u2013\u2014/]\s*")
_ROW_CAP = 400


def body_gap(text: str, a: int, b: int) -> str:
    """The text between two designators, which says whether they name one
    row."""
    return str(text or "")[a:b]


def _runs(text: str):
    """(start, end, flight) for each designator the page prints, with the
    designators a page lists as one row joined into one run."""
    marks = [(m.start(), m.end(), m.group(1).strip())
             for m in _FLIGHT.finditer(text)]
    # a connecting row is named by two designators in one list ("6E6117,
    # 6E521"), and the row is the list, not its second half: cutting between
    # them leaves the first leg with no times and the row attributed to the
    # wrong flight (AR31 stage 2, measured on the stored ixigo pages)
    runs = []
    for start, end, flight in marks:
        if runs and _JOIN.fullmatch(body_gap(text, runs[-1][1], start)):
            runs[-1] = (runs[-1][0], end, runs[-1][2] + text[runs[-1][1]:end])
        else:
            runs.append((start, end, flight))
    return runs


# a sentence ends at a full stop, semicolon, question or exclamation mark that
# is followed by space or the end of the text. "2.1h" is a duration, not two
# sentences, and a page's timetable carries no sentence ends at all
_SENT_END = re.compile(r"[.;?!](?=\s|$)")


def _clause_start(text: str, pos: int, floor: int) -> int:
    """Where the sentence holding `pos` begins, never before `floor`."""
    start = floor
    for m in _SENT_END.finditer(text, 0, pos):
        start = max(start, m.end())
    return start


def _clause_end(text: str, pos: int, ceiling: int) -> int:
    """Where the sentence holding `pos` ends, never past `ceiling`."""
    m = _SENT_END.search(text, pos, ceiling)
    return min(ceiling, m.start() + 1) if m else ceiling


def _segments(text: str):
    """(start, end, flight, capped) for each row the page prints.

    A row runs from the flight designator that names it to the next
    designator on the page. Nothing here depends on line breaks: a page that
    arrives as one string with no newlines at all still segments, and a page
    whose every cell is its own line segments the same way. The unit a row is
    cut on has to be the unit the page uses to tell rows apart, which is the
    flight number (main 12-10, AR31 stage 2).
    """
    runs = _runs(text)
    out = []
    for i, (start, _end, name) in enumerate(runs):
        nxt = runs[i + 1][0] if i + 1 < len(runs) else len(text)
        # the last row on a page has no next designator to stop it, and the
        # page's prose after the timetable would otherwise land inside the
        # row: a row is a block of a few dozen characters, not a chapter
        end = min(nxt, start + _ROW_CAP)
        out.append((start, end, name, nxt > end))
    return out


# a page can carry no flight designator at all. The goibibo Pune-Delhi page
# is that shape: 31,598 characters, eight rows, and not one designator. Its
# row is a stack of cells that starts at the airline's name - airline,
# departure, origin, duration, stops, arrival, destination, fares - so the
# row is cut there and its identity is the airline and the departure, which
# are what the page gives (main 12-10, AR33)
# what may sit between a row's airline and that row's departure: nothing, or
# the layover line a connecting row prints. Proximity alone is not enough -
# a neighbouring row's airline is a few characters away on a flattened page,
# and that is how a row came to carry another flight's times (main 12-10,
# AR33). The airline cell is the block the row starts with, and this is the
# test that it really is.
_GAP_OK = re.compile(r"\s*(?:\d{1,2}\s*h[^\n]*layover[^\n]*\s*)?", re.I)
_DISCOUNT = re.compile(r"(?i)\b(off|coupon|promo|code|cashback|emi|upi)\b")


def _air_rows(text: str):
    """(start, airline_end, airline, row_text) for each row on a page with
    no designators. A row needs the airline's own clock close by, a duration
    or a stops count between its two clocks, and a fare after them: that is
    the shape, and a sentence that names an airline in prose does not have
    it."""
    marks = [(m.start(), m.end(), m.group(0).strip())
             for m in _AIRLINE.finditer(text)]
    out = []
    for i, (start, end, name) in enumerate(marks):
        nxt = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        seg = text[end:min(nxt, end + _ROW_CAP)]
        clocks = list(_CLOCK.finditer(seg))
        if len(clocks) < 2:
            continue
        # the airline and the departure are in the same block: nothing but
        # whitespace, or the connecting row's layover line, between them
        if not _GAP_OK.fullmatch(seg[:clocks[0].start()]):
            continue
        between = seg[clocks[0].end():clocks[1].start()]
        if not (_DURATION.search(between) or _STOPS.search(between)):
            continue
        # the fares sit after the arrival, and the line after them is often a
        # discount that reads like a price ("Rs 215 OFF using code ..."): a
        # discount is not one of the row's fares
        tail = seg[clocks[1].end():]
        stop_at, pos = len(tail), 0
        for line in tail.splitlines(True):
            if _DISCOUNT.search(line):
                stop_at = pos
                break
            pos += len(line)
        seg = seg[:clocks[1].end() + stop_at]
        if not _MONEY.search(seg):
            continue
        out.append((start, end, name, seg))
    return out


_CLAIM = re.compile(r"(?i)\b(\d{1,3})\s+(?:flights?|results?|options?)\b"
                    r"(?:\s+(?:found|available|listed|shown))?")


def _claim(text: str):
    """(number, the page's own words) for the count the page states about
    itself, or (None, "")."""
    m = _CLAIM.search(str(text or ""))
    if not m:
        return (None, "")
    return (int(m.group(1)), m.group(0).strip())


def _lineno(text: str, pos: int) -> int:
    return str(text or "").count("\n", 0, max(0, pos)) + 1


def parse_page(text: str) -> ParseResult:
    """Every flight row the page prints, with the offsets each value came
    from, and a reason for every row that could not be read.

    A designator with no time anywhere in its row is not a row: pages carry
    flight numbers in links, headers and prose, and counting those as
    unreadable rows would say the page could not be read when it could. They
    are counted in `loose`, which the harness reports and the document does
    not print."""
    body = str(text or "")
    res = ParseResult()
    if not body.strip():
        res.unread.append((0, "the page carried no text"))
        return res
    res.claimed, res.claimed_text = _claim(body)
    runs = _runs(body)
    if not runs:
        # no designator anywhere on the page: the row shape is the page's
        # own stack of cells, and the identity is the airline and the
        # departure because those are the fields the page carries. Nothing
        # here invents a flight number for a page that prints none (main
        # 12-10, AR33)
        for _start, _aend, _name, _seg in _air_rows(body):
            _clocks = list(_CLOCK.finditer(_seg))
            _dep, _arr = _clocks[0], _clocks[1]
            _between = _seg[_dep.end():_arr.start()]
            _row = ParsedRow(line_start=_start, line_end=_aend + len(_seg))
            _row.cells["airline"] = Cell("airline", _name, _start, _aend)
            _row.cells["dep"] = Cell("dep", _dep.group(0),
                                     _aend + _dep.start(), _aend + _dep.end())
            _row.cells["arr"] = Cell("arr", _arr.group(0),
                                     _aend + _arr.start(), _aend + _arr.end())
            _dur = _DURATION.search(_between)
            if _dur:
                _row.cells["duration"] = _trimmed(
                    body, _aend + _dep.end(), _dur, "duration")
            _st = _STOPS.search(_between)
            if _st:
                _row.cells["stops"] = _trimmed(
                    body, _aend + _dep.end(), _st, "stops")
            _money = list(_MONEY.finditer(_seg))
            if _money:
                _row.prices = [Cell("fare", m.group(1).strip(),
                                    _aend + m.start(1), _aend + m.end(1))
                               for m in _money]
                _row.cells["fare"] = _row.prices[0]
                if len(_row.prices) == 2:
                    _row.pair = [_row.prices[1]]
            res.rows.append(_row)
    # every clock goes to at most one row: a page that prints a time once has
    # said it once, and a row that took it must not hand it to its neighbour
    # as well (main 12-10, AR32)
    taken = set()
    for i, (start, dend, flight) in enumerate(runs):
        prev_end = runs[i - 1][1] if i else 0
        nxt = runs[i + 1][0] if i + 1 < len(runs) else len(body)
        # the clause the designator sits in: a sentence, clipped to its
        # neighbouring designators. Times belong to the designator in the
        # same clause, and nothing reaches across a sentence end. The cut
        # used to run forward from a designator to the next one, so a page
        # that names a flight after its times - "leaves at 00:10 (IndiGo
        # 6E-6671)" - handed the next sentence's times to the row before it:
        # a pairing the page never made (main 12-10, AR32)
        cstart = _clause_start(body, start, prev_end)
        cend = _clause_end(body, dend, nxt)
        right = [m for m in _CLOCK.finditer(body, dend, cend)
                 if m.start() not in taken]
        left = [m for m in _CLOCK.finditer(body, cstart, start)
                if m.start() not in taken]
        side, dep, arr = "", None, None
        if len(right) >= 2 and len(left) < 2:
            # the page's own order: the times follow the flight
            side, dep, arr = "right", right[0], right[1]
        elif len(left) >= 2 and len(right) < 2:
            # the page names the flight after its times ("leaves at 00:10
            # (IndiGo 6E-6671)"): the pair in front of it is its own
            side, dep, arr = "left", left[-2], left[-1]
        elif len(left) >= 2 and len(right) >= 2:
            # a pair of times on each side gives two readings and nothing on
            # the page to choose between them, so it is refused and recorded
            # rather than picked. A guess here is the same defect as a row
            # pairing a designator with another flight's times
            res.ambiguous.append(
                (_lineno(body, start), flight,
                 "a pair of times printed on each side of this flight, so "
                 "which pair belongs to it cannot be said"))
            continue
        elif left and right:
            # one time on each side and no pair on either: the flight is
            # named in the page's prose with a time that is not its own
            res.ambiguous.append(
                (_lineno(body, start), flight,
                 "one time printed on each side of this flight and a pair on "
                 "neither, so its own times cannot be read"))
            continue
        if not side:
            # a timetable row carries both times. A designator with fewer
            # than two of its own in its clause is a mention - pages carry
            # flight numbers in links, headers and prose - and counting
            # those as unreadable rows would say the page failed when it did
            # not
            res.loose.append((_lineno(body, start), flight))
            continue
        if (_minutes(dep.group(1), dep.group(2)) is None
                or _minutes(arr.group(1), arr.group(2)) is None):
            res.unread.append(
                (_lineno(body, start), "a time that is not a clock"))
            continue
        taken.update((dep.start(), arr.start()))
        # the row's own text: from its first printed value to the end of its
        # clause, capped so the page's prose cannot land inside a row
        line_start = min(start, dep.start())
        line_end = min(cend, max(dend + _ROW_CAP, arr.end()))
        seg = body[line_start:line_end]
        row = ParsedRow(line_start=line_start, line_end=line_end)
        row.cells["flight"] = Cell("flight", flight, start, start + len(flight))
        row.cells["dep"] = Cell("dep", dep.group(0), dep.start(), dep.end())
        row.cells["arr"] = Cell("arr", arr.group(0), arr.start(), arr.end())
        money = list(_MONEY.finditer(seg))
        if money:
            row.prices = [Cell("fare", m.group(1).strip(),
                               line_start + m.start(1),
                               line_start + m.end(1))
                          for m in money]
            if row.prices:
                row.cells["fare"] = row.prices[0]
            if len(row.prices) == 2:
                row.pair = [row.prices[1]]
        dur = _DURATION.search(seg)
        if dur:
            row.cells["duration"] = _trimmed(body, line_start, dur,
                                             "duration")
        stops = _STOPS.search(seg)
        if stops:
            row.cells["stops"] = _trimmed(body, line_start, stops, "stops")
        air = _AIRLINE.search(seg)
        if air:
            row.cells["airline"] = _trimmed(body, line_start, air, "airline")
        res.rows.append(row)
    # one page can print the same flight in more than one block - the
    # combined Pune-Delhi page lists 6E6671 four times - and the same flight
    # at the same time is one row, not four. The repeats are counted, not
    # silently dropped, so the harness can show them
    kept, seen = [], set()
    for row in res.rows:
        key = (row.flight, row.cells["dep"].text,
               row.cells["arr"].text if "arr" in row.cells else "")
        if key in seen:
            res.repeats.append(key)
            continue
        seen.add(key)
        kept.append(row)
    res.rows = kept
    if not res.rows and not res.unread:
        # a page whose only flights print their times where which ones belong
        # to them cannot be said is not a page without times: the reason says
        # which of the two it is, because a sentence that says the page
        # carried no row with a time over a page that printed both is its own
        # false claim (main 12-10, AR32)
        res.unread.append(
            (0, "the times printed around each flight on this page, and which "
                "ones belong to it cannot be said")
            if res.ambiguous else
            (0, "no row carried a flight number and a time together"))
    return res


_POSITIONAL = ("dep", "arr", "fare")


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
    # only a field whose POSITION carries its meaning is ambiguous when the
    # text appears twice: two clocks or two prices on one row cannot be told
    # apart, while a name or a stops count printed twice says the same thing
    # both times
    if cell.field in _POSITIONAL and segment.count(cell.text) != 1:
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
        # spacing, commas and dashes around a designator are what the two
        # methods disagree about ("6E6117, 6E521"), so this one keeps the
        # letters and digits only and asks whether the value is in the line
        def _bare(v):
            return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())
        want = _bare(cell.text)
        if want and want not in _bare(line):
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
    # a row printing a pair is what these pages do, and the document prints
    # the one the row carries with a note naming the other (AR21, AR29). More
    # than a pair cannot be resolved to a fare, and printing the page's whole
    # price set as a row's fare is the wall AR30 refused.
    if len(row.prices) > 2:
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
                stated = _stated_minutes(dur.text)
                # a row that lands the next day prints its full elapsed time
                # (08:10 to 09:15 next day is 25h 5m), so the row's own
                # times have to be read both ways before its duration is
                # called wrong
                if stated is not None and min(abs(stated - span),
                                              abs(stated - span - 1440)) > 5:
                    out.append(
                        f"duration: the row's own times are {span} minutes "
                        f"and it states {stated}, so its times or its "
                        "duration are in the wrong columns")
    return out


_READER_WORDS = (
    ("prices and the page does not say which is charged",
     "each flight prints more than one price and the page does not say "
     "which is charged"),
    ("prints this text more than once",
     "the same value is printed more than once for one flight"),
    ("wrong columns",
     "the times and the duration printed for a flight disagree"),
    ("does not carry this text",
     "a value could not be found again on the page"),
    ("outside the row",
     "a value was read from outside the flight it belongs to"),
)


def _reader_reason(problems) -> str:
    """The most common refusal, in the reader's words."""
    counts = {}
    for p in problems or ():
        for key, words in _READER_WORDS:
            if key in str(p):
                counts[words] = counts.get(words, 0) + 1
                break
    if not counts:
        return ""
    return max(counts, key=counts.get)


def reader_sentence(res: ParseResult, printed: int = None,
                    problems=()) -> str:
    """What to tell the reader when the page could not be read, in their
    words: never a shorter table pretending to be the whole page.

    `printed` is how many of the rows this page produced made it into the
    document. A page that produced rows and printed none says so and says
    why: an empty sentence over an empty table is the page claiming it held
    nothing (main 12-10, AR31)."""
    if not res.rows and res.ambiguous:
        n = len(res.ambiguous)
        return (f"This page prints {n} flight{'s' if n != 1 else ''} with "
                "times around them, and which times belong to which flight "
                "cannot be told from the page, so the document does not show "
                "them.")
    if res.rows and printed is not None and printed == 0:
        n = len(res.rows)
        why = _reader_reason(problems)
        return (f"This page lists {n} flight{'s' if n != 1 else ''}, and "
                "none of them could be read off it with certainty, so the "
                "document does not show them"
                + (f" ({why})." if why else "."))
    if not res.unread:
        return ""
    fields = []
    for _n, why in res.unread:
        w = str(why)
        for key, words in (("departure", "departure times"),
                           ("arrival", "arrival times"),
                           ("flight number", "flight numbers"),
                           ("no row", "any flight rows")):
            if key in w and words not in fields:
                fields.append(words)
    named = (", ".join(fields[:-1]) + " and " + fields[-1] if len(fields) > 1
             else (fields[0] if fields else "the flight rows"))
    return (f"This page's layout could not be read for {named}, so the "
            "document does not show them.")
