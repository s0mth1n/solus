"""The document is rendered from rows we hold, so it cannot contain what we
do not hold. These are the cases that bit us one lane at a time."""

import json
import subprocess

from stick import docgen
from stick import rows as R


def _pdf_text(path):
    return subprocess.run(["pdftotext", path, "-"], capture_output=True,
                          text=True).stdout


def test_a_document_is_rendered_from_rows_we_hold(tmp_path):
    raws = [
        {"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
         "airline": "IndiGo", "fare": "6,965",
         "fare_source": "ixigo"},
        {"dep": "08:50", "arr": "11:15", "flight": "QP 1802",
         "airline": "Akasa Air", "fare": "9,454"},
    ]
    rows, rejected = R.accept_all(raws, ["https://www.ixigo.com/flights"])
    assert not rejected
    body = R.render_body(rows)
    path = str(tmp_path / "f.pdf")
    docgen.build_pdf("Flights Pune to Delhi", body, path)
    txt = _pdf_text(path)
    # the duration is computed from the row's own times, not read: 07:25 to
    # 09:35 is 2h 10m, and the source said 2h 5m in two runs
    assert "2h 10m" in txt and "2h 05m" not in txt, txt
    # a fare with no source of its own says so, in its own cell
    assert "Rs 9,454 (not confirmed)" in txt, txt
    # and the count in the sentence is the length of the list
    # the reply is one fare, not the table again (REG-208, reply half)
    assert R.cover(rows).startswith("2 flights,"), R.cover(rows)
    assert R.cover(rows).count("Rs ") == 1, R.cover(rows)


def test_a_row_cannot_carry_two_values_in_one_cell():
    """AJ4 printed "07:25/07:30" inside one cell: two sources disagreeing,
    which is our uncertainty handed to him to resolve."""
    row, problems = R.accept({"dep": "07:25/07:30", "arr": "09:35",
                              "flight": "6E 2375"})
    assert row is None and any("holds two values" in p for p in problems)


def test_a_span_is_not_a_row():
    row, problems = R.accept({"dep": "00:15", "arr": "22:00",
                              "flight": "6E 6671"})
    assert row is None and any("not a flight" in p for p in problems)


def test_an_invented_designator_is_refused_whatever_its_digits():
    for code in ("AKJ620C", "AKJ1802", "ZZ9999"):
        row, problems = R.accept({"dep": "09:10", "arr": "11:00",
                                  "flight": code})
        assert row is None, code
        assert any("not an airline code" in p for p in problems), problems


def test_a_fare_cites_a_source_the_document_cites():
    row, problems = R.accept({"dep": "08:50", "arr": "11:15",
                              "fare": "10,579", "fare_source":
                              "makemytrip.com"},
                             ["https://www.ixigo.com/flights/pnq-del"])
    assert row is None and any("does not cite" in p for p in problems)


def test_a_row_that_crosses_midnight_keeps_its_duration():
    rows, rejected = R.accept_all([{"dep": "23:50", "arr": "01:20",
                                    "flight": "AI 1838"}])
    assert not rejected
    assert rows[0].duration == 90 and rows[0].overnight()


def test_the_renderer_prints_every_field_it_declares():
    rows, _ = R.accept_all([{"dep": "08:50", "flight": "QP 1802"}])
    body = R.render_body(rows)
    head = body.splitlines()[0]
    assert head.count("|") == len(R.FIELDS) + 1, head
    row = body.splitlines()[2]
    assert row.count("|") == len(R.FIELDS) + 1, row
    # a field the row does not carry says so, and nothing is invented
    assert "not stated" in row


def test_money_keeps_its_paise_and_says_when_it_has_none():
    """A fare is money: 6,965.50 is not 6,965, and a whole-rupee fare prints
    without a decimal. Rounding here would be inventing a number."""
    rows, _ = R.accept_all([
        {"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
         "airline": "IndiGo", "fare": "6,965.50", "fare_source": "ixigo"},
        {"dep": "06:00", "arr": "08:10", "flight": "QP 1802",
         "airline": "Akasa Air", "fare": "15,625.00",
         "fare_source": "ixigo"},
    ], ["https://www.ixigo.com/x"])
    body = R.render_body(rows)
    assert "Rs 6,965.50" in body and "Rs 15,625" in body, body
    assert "15,625.00" not in body, body


def test_a_deployment_can_extend_the_designator_set(tmp_path):
    """The designator set is a static list, so it drifts: a new carrier is
    legitimate and will be refused. Refusing is the visible direction, and a
    deployment can extend the set without a code change."""
    import json
    (tmp_path / "airline_codes.json").write_text(
        json.dumps({"codes": {"XX": "Test Air"}}))
    codes = R.load_codes(str(tmp_path))
    row, problems = R.accept({"dep": "09:10", "arr": "11:00",
                              "flight": "XX1234"}, None, codes)
    assert row is not None and not problems
    # without the extension the same row is refused, and the refusal names
    # the code so the list can be corrected
    row2, problems2 = R.accept({"dep": "09:10", "arr": "11:00",
                                "flight": "XX1234"}, None, R.load_codes(None))
    assert row2 is None and "XX1234" in problems2[0]


def test_a_note_in_our_register_never_reaches_his_document():
    """Three register leaks in one night: a guard's reasoning, a worker's
    failed-fetch note, and "His exact message: ..." printed inside the
    artefact. A field is either written for him or it is not renderable."""
    rows, _ = R.accept_all([{"dep": "08:50", "arr": "11:15",
                             "flight": "QP 1802"}])
    body = R.render_body(rows, notes=[
        "A row was removed because the guard refused it.",
        "",
        "Fares are from ixigo on 10 December 2026.",
    ])
    assert "removed" not in body and "guard" not in body, body
    assert "Fares are from ixigo" in body, body
    assert "\n\n\n" not in body, body       # no empty section either
    assert not R.register_ok("the parser dropped it")
    assert R.register_ok("Fares are from ixigo on 10 December 2026.")


def test_a_midnight_arrival_carries_the_day_it_lands_on():
    """23:50 to 01:20 on a page dated one day is a true pair that reads
    backwards. The arrival says which day it lands on."""
    rows, rejected = R.accept_all([
        {"dep": "23:50", "arr": "01:20", "flight": "AI 1838",
         "airline": "Air India"},
        {"dep": "08:50", "arr": "11:15", "flight": "QP 1802",
         "airline": "Akasa Air"},
    ], ["https://www.ixigo.com/flights"])
    assert not rejected
    body = R.render_body(rows)
    assert "01:20 +1" in body
    assert "11:15 +1" not in body
    assert "| 1h 30m |" in body


def test_a_header_word_is_never_split_by_the_layout():
    """The column floor is the widest unbreakable word, so our own layout
    cannot break "Duration" into "Duratio / n"."""
    long_name = ("SpiceJet Regional Connect International Airways Limited of "
                 "India Private Limited Domestic Operations")
    rows, rejected = R.accept_all([
        {"dep": "12:05", "arr": "14:20", "flight": "SG 8196",
         "airline": long_name},
        {"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
         "airline": "IndiGo", "fare": "6,965", "fare_source": "ixigo"},
    ], ["https://www.ixigo.com/flights"])
    assert not rejected
    table = [[c.strip() for c in ln.strip().strip("|").split("|")]
             for ln in R.render_body(rows).splitlines() if ln.startswith("|")]
    table = [r for r in table if not set("".join(r)) <= set("-: ")]

    class _Doc:
        @staticmethod
        def get_string_width(text):
            return len(text) * 1.7

    widths = docgen._col_widths(_Doc, table)
    head = table[0]
    for i, name in enumerate(head):
        assert widths[i] >= _Doc.get_string_width(name), name
    # and the long name still has to wrap rather than widen the page
    airline = head.index("Airline")
    assert widths[airline] < _Doc.get_string_width(long_name)


def test_a_designator_outside_the_domestic_set_leaves_a_trace():
    """Accepted, not refused - the map is not a register of truth, but a
    retired code accepted in silence is the direction that hurts."""
    rows, rejected = R.accept_all([
        {"dep": "07:25", "arr": "09:35", "flight": "EK 500",
         "airline": "Emirates"},
        {"dep": "08:50", "arr": "11:15", "flight": "QP 1802",
         "airline": "Akasa Air"},
    ], ["https://www.ixigo.com/flights"])
    assert not rejected
    assert R.rare_designators(rows) == ["EK 500"]


class _Cfg:
    """The one attribute _task_rows_guard needs from the real config."""
    timezone = "Asia/Kolkata"


def test_a_reply_cannot_state_a_flight_the_rows_do_not_hold():
    """The row set is the task's state, so a message answering for the task
    cannot name a flight or a fare the rows do not carry."""
    import json
    import time

    from stick.agent import Stick as Agent

    from datetime import datetime
    from zoneinfo import ZoneInfo

    # the row's day is the owner's day: the guard reads the configured
    # zone, and time.strftime here read the process one (the live box runs
    # UTC, so near midnight IST the two disagree and a fresh row looked
    # stale). The stub now carries the same clock the real agent has.
    rows = [{"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
             "airline": "IndiGo", "fare": "Rs 6,965.50",
             "date": datetime.now(ZoneInfo("Asia/Kolkata"))
                     .strftime("%Y-%m-%d")}]

    class _Store:
        @staticmethod
        def last_delivered_task():
            return {"id": "t1", "finished": time.time()}

        @staticmethod
        def kv_get(key):
            return json.dumps(rows) if key.startswith("doc_rows:") else ""

        @staticmethod
        def kv_set(key, value):
            return None

    class _Agent:
        store = _Store()
        cfg = _Cfg()
        _local_now = Agent._local_now

        @staticmethod
        def trace(*a, **k):
            return None

    out, dropped = Agent._task_rows_guard(
        _Agent(), "I found QP 1802 at Rs 15,625. 6E 2375 is the one in the "
                  "document, at Rs 6,965.50.")
    assert "QP 1802" not in out and "15,625" not in out
    assert "6E 2375" in out
    assert len(dropped) == 1


def test_a_reply_from_an_earlier_day_says_which_day_it_answers_from():
    import json
    import time

    from stick.agent import Stick as Agent

    rows = [{"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
             "airline": "IndiGo", "fare": "Rs 6,965.50",
             "date": "2026-12-09"}]

    class _Store:
        @staticmethod
        def last_delivered_task():
            return {"id": "t1", "finished": time.time()}

        @staticmethod
        def kv_get(key):
            return json.dumps(rows) if key.startswith("doc_rows:") else ""

        @staticmethod
        def kv_set(key, value):
            return None

    class _Agent:
        store = _Store()
        cfg = _Cfg()
        _local_now = Agent._local_now

        @staticmethod
        def trace(*a, **k):
            return None

    out, _ = Agent._task_rows_guard(
        _Agent(), "6E 2375 is still the cheapest at Rs 6,965.50.")
    assert "2026-12-09" in out
    assert out.startswith("From the rows gathered on 2026-12-09")


def _ctx(store):
    class _Ctx:
        task_id = "t9"

        def __init__(self):
            self.store = store

        @staticmethod
        def trace(*a, **k):
            return None

    return _Ctx()


class _KV:
    def __init__(self):
        self.d = {}

    def kv_set(self, k, v):
        self.d[k] = v

    def kv_get(self, k):
        return self.d.get(k)


def test_a_table_in_the_body_is_never_read_back_as_rows():
    """The parser is not a row source: a markdown table carries no span and
    no URL, so nothing it produced could ever be traced (live 12-10, AO1:
    five rows, every span empty, five rows describing three flights)."""
    from stick.tools import _doc_rows_state

    kv = _KV()
    body = ("| Departs | Arrives | Duration |\n| --- | --- | --- |\n"
            "| 07:30 | 09:35 | 2h 05m |\n| 08:50 | 11:15 | 2h 25m |\n")
    out = _doc_rows_state(_ctx(kv), body, ["https://www.ixigo.com/flights"])
    assert kv.kv_get("doc_rows:t9") == "[]"          # nothing held
    assert kv.kv_get("rows_contract:t9") == "prose-table:2"
    assert kv.kv_get("rows_prose_table:n") == "1"
    assert out == body                               # the body is untouched


def test_the_delivered_body_is_rendered_from_the_rows_the_worker_sent():
    """The document goes through the renderer, and the rows it renders are
    the worker's data - the body is not a row source at all."""
    from stick.tools import _doc_rows_state

    kv = _KV()
    page = "6E 2375 IndiGo 07:25 09:35 6,965"
    kv.d["page_text:h1"] = page
    ctx = _ctx(kv)
    ctx.page_texts = {"https://www.ixigo.com/x": "h1"}
    out = _doc_rows_state(
        ctx, "Flights for the morning.", ["https://www.ixigo.com/x"],
        rows=[{"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
               "airline": "IndiGo", "fare": "6,965", "fare_source": "ixigo",
               "span": page, "source": "https://www.ixigo.com/x"}])
    assert kv.kv_get("rows_contract:t9") == "worker:rows:1"
    held = json.loads(kv.kv_get("doc_rows:t9"))
    assert held[0]["fare"] == 696500        # money is held in paise
    assert held[0]["span"] == page
    assert held[0]["source_hash"] == "h1"   # the row points at stored text
    assert out.startswith("| Flight | Airline | Departs | Arrives |")
    assert "Flights for the morning." not in out
    assert "2h 10m" in out                  # computed, not read from a page


def test_a_row_is_checked_against_the_one_span_it_came_from():
    """REG-88: two flights at the same minute with a fare each, every field
    individually plausible. One span for the whole row makes the pairing
    structural - the departure and the flight number must be in the same
    contiguous piece of source text."""
    span = "IndiGo 6E 2375 07:25 09:35 6,965.50"
    row, problems = R.accept({"dep": "07:25", "arr": "09:35",
                              "flight": "6E 2375", "airline": "IndiGo",
                              "fare": "6,965.50", "span": span})
    assert row is not None, problems
    assert row.span == span            # kept verbatim, not consumed
    assert not row.unverified
    # the departure is in the span, the flight number is not: the two were
    # read from different places and the row says so by being refused
    bad, why = R.accept({"dep": "07:25", "arr": "09:35",
                         "flight": "QP 1802", "airline": "IndiGo",
                         "fare": "6,965.50", "span": span})
    assert bad is None and "not in the span this row quoted" in why[0]
    # a fare the span does not carry is refused too
    bad2, why2 = R.accept({"dep": "07:25", "arr": "09:35",
                           "flight": "6E 2375", "airline": "IndiGo",
                           "fare": "9,454", "span": span})
    assert bad2 is None and "not in the span this row quoted" in why2[0]


def test_a_row_with_no_span_is_unattributed_rather_than_verified():
    """A row the worker could not trace to its source is not a pass: it is
    unattributed, the same rule the fare follows."""
    row, problems = R.accept({"dep": "07:25", "arr": "09:35",
                              "flight": "6E 2375", "airline": "IndiGo"})
    assert row is not None, problems
    assert row.unverified
    back = R.Row.from_dict(row.to_dict())
    assert back.unverified and back.span == ""


def test_the_worker_supplies_rows_with_their_span_and_the_document_comes_from_them():
    """The row source is the worker's data, not its markdown. A row that
    carries its source text and the page it came from is rendered; a row that
    does not is refused."""
    from stick.tools import _doc_rows_state

    kv = _KV()
    span = "6E 2375 IndiGo 07:25 09:35 6,965.50"
    kv.d["page_text:h1"] = span
    ctx = _ctx(kv)
    ctx.page_texts = {"https://www.ixigo.com/flights": "h1"}
    rows = [{"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
             "airline": "IndiGo", "fare": "6,965.50", "span": span,
             "source": "https://www.ixigo.com/flights"},
            {"dep": "08:50", "arr": "11:15", "flight": "QP 1802",
             "airline": "Akasa Air"}]
    out = _doc_rows_state(ctx, "", ["https://www.ixigo.com/flights"],
                          rows=rows)
    assert out.startswith("| Flight | Airline | Departs")
    assert kv.kv_get("rows_contract:t9") == "worker:rows:1/dropped:1"
    held = json.loads(kv.kv_get("doc_rows:t9"))
    assert held[0]["span"] == span       # kept with the row, not consumed


def test_no_row_surviving_the_schema_builds_no_document():
    """Every row failing is a legitimate result and it says so in a
    sentence: no document, not a quiet prose one."""
    from stick.tools import _doc_rows_state

    kv = _KV()
    out = _doc_rows_state(_ctx(kv), "", ["https://www.ixigo.com/flights"],
                          rows=[{"dep": "07:25", "arr": "09:35",
                                 "flight": "6E 2375", "airline": "IndiGo"}])
    assert out is None
    assert kv.kv_get("rows_contract:t9") == "rejected:1"


def test_the_title_says_what_the_rows_contain():
    """AM1/AM2: a heading claiming a 9am departure over rows between 00:10
    and 05:10 is text about the rows written without reading them."""
    rows, _ = R.accept_all([
        {"dep": "00:10", "arr": "02:20", "flight": "6E 521",
         "airline": "IndiGo"},
        {"dep": "05:10", "arr": "07:20", "flight": "AI 2470",
         "airline": "Air India"},
    ])
    out = R.title_with_window(
        "Flights Pune to Delhi, 10 December 2026 - 9am IST Departure", rows)
    assert "nothing at 09:00" in out and "00:10 to 05:10" in out
    assert "9am" not in out
    assert out.startswith("Flights Pune to Delhi, 10 December 2026")
    # a title a row can answer is left alone
    same = "Flights Pune to Delhi - 5am"
    assert R.title_with_window(same, rows) == same
    # and a title with no time claim is not touched at all
    plain = "Flights Pune to Delhi, 10 December 2026"
    assert R.title_with_window(plain, rows) == plain


def test_a_title_claiming_an_hour_no_row_can_answer_is_rewritten_in_any_notation():
    """AM1/AM2 IN 24-HOUR FORM (main 12-17).

    The guard read the title with its own digits-with-am/pm pattern, so
    "- 18:00 Departure" over rows between 00:10 and 05:10 was left exactly
    as written: a heading claiming an hour no row can answer, which is the
    AM1/AM2 defect and has nothing to do with am/pm. The title is read by
    the resolver now, so the notation is not the question - whether a row
    can answer the hour is.
    """
    rows, _ = R.accept_all([
        {"dep": "00:10", "arr": "02:20", "flight": "6E 521",
         "airline": "IndiGo"},
        {"dep": "05:10", "arr": "07:20", "flight": "AI 2470",
         "airline": "Air India"},
    ])
    out = R.title_with_window(
        "Flights Pune to Delhi - 18:00 Departure", rows)
    assert "nothing at 18:00" in out, out
    assert "00:10 to 05:10" in out, out
    assert "- 18:00 Departure" not in out, out
    assert out.startswith("Flights Pune to Delhi"), out
    # a row CAN answer 00:10, so the same notation is left alone: the fix is
    # about the claim, not about the way the hour is written
    same = "Flights Pune to Delhi - 00:10 Departure"
    assert R.title_with_window(same, rows) == same
    # and the word clock the resolver reads with an "at"
    at_nine = R.title_with_window(
        "Flights Pune to Delhi - departure at nine", rows)
    assert "nothing at 09:00" in at_nine, at_nine


def test_the_window_marker_sits_in_the_departure_cell():
    """A marker in the last cell is read as a claim about whatever that cell
    holds: beside a fare it says the fare is outside the hour, which a fare
    cannot be (live 12-10, AM1/AO1)."""
    from stick.agent import _rows_outside_window

    body = ("| Flight | Airline | Departs | Arrives | Fare |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| 6E 672 | IndiGo | 20:40 | 22:55 | Rs 12,273 |\n")
    out, n = _rows_outside_window(body, ["9:00"])
    assert n == 1
    cells = [c.strip() for c in out.splitlines()[2].strip().strip("|")
             .split("|")]
    assert "outside the hour asked for" in cells[2]     # the departure
    assert "outside the hour asked for" not in cells[-1]  # never the fare


def test_a_span_must_be_in_the_text_the_run_read_from_that_page():
    """No check that reads the span can establish that the span came from the
    page: a span with the right flight number, the right times and two
    plausible prices can be invented (live 12-10, REG-99). The span must
    appear in the stored page text, character for character."""
    page = ("IndiGo 6E 2375 07:25 09:35 Rs 6,965.50 base Rs 6,465.50 "
            "discounted")
    raw = {"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
           "airline": "IndiGo", "fare": "6,965.50",
           "span": ("IndiGo 6E 2375 07:25 09:35 Rs 6,965.50 base "
                    "Rs 6,465.50 discounted"),
           "source_url": "https://www.ixigo.com/f", "source_hash": "abc"}
    row, problems = R.accept(raw, span_text=page)
    assert row is not None, problems
    assert row.source_hash == "abc"
    # a quote that is not the page's text but whose values are all on the
    # page's line for the flight is a transcription, not an invention: the
    # row keeps the page's own line as its evidence and the replaced quote is
    # recorded (live 12-10, AR31 - six correct rows were refused as invented)
    bad = dict(raw, span="IndiGo 6E 2375 07:25 09:35 Rs 5,999")
    got, why = R.accept(bad, span_text=page)
    assert got is not None, why
    assert got.span == page, got.span
    assert "5,999" in got.span_widened, got.span_widened
    # a price the page does not carry for this flight is still refused, and
    # the refusal names the page it searched (AR28)
    worse = dict(raw, fare="5,999", span="IndiGo 6E 2375 07:25 09:35 Rs 5,999")
    gone, why2 = R.accept(worse, span_text=page)
    assert gone is None, why2
    assert any("not in the page it cites" in w for w in why2), why2
    # and a span with no stored page behind it cannot be checked, so it fails
    got2, why2 = R.accept(raw, span_text="")
    assert got2 is None and any("cannot be checked" in w for w in why2)


def test_a_two_fare_cell_is_accepted_and_prints_both(tmp_path):
    """REG-217: the page prints a fare and its twin in one cell
    ("Rs 11,346 (Rs 10,746)"). The contract rejected it as "not one
    number", so every row on that page was refused and the document only
    appeared after a repair round.

    Fails when the shape check goes back to a single-number fare: the row
    is refused with field "fare"."""
    raws = [{"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
             "airline": "IndiGo", "fare": "Rs 11,346 (Rs 10,746)",
             "fare_source": "ixigo"}]
    rows, rejected = R.accept_all(raws, ["https://www.ixigo.com/flights"])
    assert not rejected, rejected
    assert len(rows) == 1
    cells = R._cell_values(rows[0])
    # both numbers, in the page's order, neither dropped
    assert "11,346" in cells["fare"] and "10,746" in cells["fare"], cells


def test_the_rows_guard_reads_today_from_the_agents_own_clock():
    """The guard's "today" is the owner's day, not the process's.

    solus/day-timezone changed this line from time.strftime("%Y-%m-%d") to
    self._local_now(): the live box runs UTC, so a reply sent at 00:30 IST
    was checked against yesterday and a row gathered that morning was
    called stale. This pins the mechanism rather than the wording - the
    guard must ask the agent's clock, and the day it gets is the day it
    uses."""
    import json
    import time

    from datetime import datetime
    from zoneinfo import ZoneInfo

    from stick.agent import Stick as Agent

    owner_day = datetime(2026, 12, 17, 0, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
    rows = [{"dep": "07:25", "arr": "09:35", "flight": "6E 2375",
             "airline": "IndiGo", "fare": "Rs 6,965.50",
             "date": "2026-12-17"}]

    class _Store:
        @staticmethod
        def last_delivered_task():
            return {"id": "t1", "finished": time.time()}

        @staticmethod
        def kv_get(key):
            return json.dumps(rows) if key.startswith("doc_rows:") else ""

        @staticmethod
        def kv_set(key, value):
            return None

    class _Agent:
        store = _Store()
        calls = []

        def _local_now(self, ts=None):
            self.calls.append(ts)
            return owner_day

        @staticmethod
        def trace(*a, **k):
            return None

    agent = _Agent()
    out, _ = Agent._task_rows_guard(
        agent, "6E 2375 is still the cheapest at Rs 6,965.50.")
    assert agent.calls, ("the guard read the process clock, not the "
                         "agent's zone")
    # the row is from the day the agent's clock says it is: not stale
    assert not out.startswith("From the rows gathered on"), out
    assert "6E 2375" in out
