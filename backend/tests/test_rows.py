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
