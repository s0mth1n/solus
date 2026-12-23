"""The sheet he gets is one he could file.

A list of rows still leaves him adding up the food, then the fuel, then the
rest, by hand. The sheet now carries the subtotals per category, flags the
rows that were not checked, names the rows that are in no total, and never
adds one currency to another. Every subtotal is the sheet's own figures, so
the categories add up to the total line above them.
"""

import json

from test_core import make_app
from stick import receipt, tools

CLEAN = {
    "vendor": "Saffron Kitchen", "date": "14/12/2026", "currency": "INR",
    "total": "1,240.00",
    "lines": [{"label": "Butter chicken", "amount": "1,240.00",
               "confident": True}], "unread": [], "notes": [],
}
FUEL = {
    "vendor": "Shell Petrol Pump", "date": "11/12/2026", "currency": "INR",
    "total": "1,800.00",
    "lines": [{"label": "Fuel", "amount": "1,800.00", "confident": True}],
    "unread": [], "notes": [],
}
LUNCH = {
    "vendor": "Cafe Mocha", "date": "12/12/2026", "currency": "INR",
    "total": "620.00",
    "lines": [{"label": "Lunch", "amount": "620.00", "confident": True}],
    "unread": [], "notes": [],
}
SHORT = {
    "vendor": "Trattoria Roma", "date": "12/12/2026", "currency": "EUR",
    "total": "1.234,56",
    "lines": [{"label": "Cena", "amount": "1.100,00", "confident": True}],
    "unread": [], "notes": [],
}
NO_TOTAL = {
    "vendor": "Corner Shop", "date": "13/12/2026", "currency": "INR",
    "total": "", "lines": [{"label": "x", "amount": "", "confident": False}],
    "unread": ["the total is torn off"], "notes": [],
}


def _rows_of(readings):
    return [receipt.expense_row(receipt.check(receipt.parse(r)))
            for r in readings]


def test_the_sheet_carries_a_subtotal_per_category():
    report = receipt.sheet_report("/tmp/x.csv", _rows_of([CLEAN, FUEL, LUNCH]))
    assert "Totals by category INR:" in report, report
    assert "- food: 1,860.00 INR across 2 receipt(s)" in report, report
    assert "- fuel: 1,800.00 INR across 1 receipt(s)" in report, report


def test_the_subtotals_add_up_to_the_total_line():
    rows = _rows_of([CLEAN, FUEL, LUNCH])
    report = receipt.sheet_report("/tmp/x.csv", rows)
    total, _certain = receipt.sheet_total(rows)
    assert f"total {total}" in report, report
    d = receipt.category_totals(rows)
    got = sum(b["total"] for b in d["INR"].values())
    assert receipt._grouped(got, "us") == total, (got, total)


def test_two_currencies_are_never_added_together():
    report = receipt.sheet_report("/tmp/x.csv", _rows_of([CLEAN, SHORT]))
    assert "Totals by category INR:" in report, report
    assert "Totals by category EUR:" in report, report
    assert "I have not added one currency to another" in report, report


def test_a_row_that_was_not_checked_is_flagged_in_its_category():
    report = receipt.sheet_report("/tmp/x.csv", _rows_of([CLEAN, SHORT]))
    line = [ln for ln in report.split("\n") if ln.startswith("- food:")][0]
    assert "not checked" in line, line


def test_a_row_in_no_total_is_named_and_in_no_category():
    rows = _rows_of([CLEAN, NO_TOTAL])
    report = receipt.sheet_report("/tmp/x.csv", rows)
    assert "Corner Shop" in report, report
    d = receipt.category_totals(rows)
    assert list(d["INR"]) == ["food"], d
    assert d["INR"]["food"]["count"] == 1, d


def test_the_tool_gives_him_the_report(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app._extra_tools = []
    app._wire_modules()
    paths = []
    order = [CLEAN, FUEL]
    for i, _r in enumerate(order):
        p = tmp_path / f"r{i}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        paths.append(str(p))
    old = receipt._see

    async def fake(app_, data):
        return json.dumps(order.pop(0))
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": paths, "name": "december"}, ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    assert "Totals by category INR:" in out, out
    assert "- food: 1,240.00 INR across 1 receipt(s)" in out, out
    assert "Nothing was filed, submitted or sent" in out, out
