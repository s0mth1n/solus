"""The document is rendered from rows we hold, so it cannot contain what we
do not hold. These are the cases that bit us one lane at a time."""

import subprocess

from solus import docgen
from solus import rows as R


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
    assert "Rs 9,454 (unattributed)" in txt, txt
    # and the count in the sentence is the length of the list
    assert R.cover(rows).startswith("2 flights:"), R.cover(rows)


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
        {"dep": "07:25", "arr": "09:35", "fare": "6,965.50",
         "fare_source": "ixigo"},
        {"dep": "06:00", "arr": "08:10", "fare": "15,625.00",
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
