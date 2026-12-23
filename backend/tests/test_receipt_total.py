"""A partial total never looks complete.

Live 12-16: the sheet line said "total 3,749.00 - the total is partial: it
leaves out or flags the rows marked below". Two things were wrong with that
sentence. It did not say which rows, and it was not even true of all of them:
a row whose lines did not add up was counted inside the figure while a row
with no amount read was silently outside it. A number that looks complete is
worse than no number.

What is pinned here: the total line names the rows it counted but could not
check, names the rows it could not add at all, and says in the same breath
that it is not the whole spend. A clean sheet says none of that.
"""

import json
import re

from test_core import make_app
from stick import receipt, tools

CLEAN = {
    "vendor": "Saffron Kitchen", "date": "14/12/2026", "currency": "INR",
    "total": "1,240.00",
    "lines": [{"label": "Butter chicken", "amount": "1,240.00",
               "confident": True}],
    "unread": [], "notes": [],
}

FUEL = {
    "vendor": "Shell Petrol Pump", "date": "11/12/2026", "currency": "INR",
    "total": "1,800.00",
    "lines": [{"label": "Fuel", "amount": "1,800.00", "confident": True}],
    "unread": [], "notes": [],
}

# the lines do not add up to the printed total: a row that cannot be checked
SHORT = {
    "vendor": "Cafe Mocha", "date": "10/12/2026", "currency": "INR",
    "total": "600.00",
    "lines": [{"label": "Coffee", "amount": "250.00", "confident": True},
              {"label": "Cake", "amount": "200.00", "confident": True}],
    "unread": [], "notes": [],
}

# no total was read at all: a row the sum cannot include
NO_TOTAL = {
    "vendor": "Corner Shop", "date": "13/12/2026", "currency": "INR",
    "total": "",
    "lines": [{"label": "Something", "amount": "", "confident": False}],
    "unread": ["the total is torn off"], "notes": [],
}


def _app(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app._extra_tools = []
    app._wire_modules()
    return app, srv


def _sheet(tmp_path, readings):
    app, srv = _app(tmp_path)
    paths = []
    for i, _r in enumerate(readings):
        p = tmp_path / f"r{i}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        paths.append(str(p))
    old = receipt._see
    order = list(readings)

    async def fake(app_, data):
        return json.dumps(order.pop(0))
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": paths, "name": "december"},
            ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    return out, app


def _total_line(out):
    return [ln for ln in out.split("\n") if "receipt(s), in date order" in ln][0]


# ---- the sheet's total line -------------------------------------------

def test_a_row_that_could_not_be_checked_is_named_in_the_total_line(tmp_path):
    out, _app_ = _sheet(tmp_path, [CLEAN, FUEL, SHORT])
    line = _total_line(out)
    assert "the total is partial" in line, line
    assert "Cafe Mocha" in line, line
    assert "could not be checked" in line, line
    assert "not the whole spend" in line, line
    # the three figures are still all in it: it counts them, it does not hide
    assert "3,640.00" in line, line


def test_a_row_it_could_not_add_is_named_and_not_quietly_dropped(tmp_path):
    out, _app_ = _sheet(tmp_path, [CLEAN, FUEL, NO_TOTAL])
    line = _total_line(out)
    assert "the total is partial" in line, line
    assert "Corner Shop" in line, line
    assert "leaves out" in line, line
    assert "not the whole spend" in line, line
    assert "3,040.00" in line, line          # only the two that were read


def test_both_kinds_of_shortfall_are_named_together(tmp_path):
    out, _app_ = _sheet(tmp_path, [CLEAN, SHORT, NO_TOTAL])
    line = _total_line(out)
    assert "Cafe Mocha" in line and "Corner Shop" in line, line
    assert "could not be checked" in line and "leaves out" in line, line


def test_a_complete_sheet_does_not_say_partial(tmp_path):
    out, _app_ = _sheet(tmp_path, [CLEAN, FUEL])
    line = _total_line(out)
    assert "partial" not in line, line
    assert "not the whole spend" not in line, line
    assert "3,040.00" in line, line


def test_the_detail_says_certain_only_when_nothing_is_short(tmp_path):
    rows = [receipt.expense_row(receipt.check(receipt.parse(CLEAN))),
            receipt.expense_row(receipt.check(receipt.parse(FUEL)))]
    d = receipt.sheet_total_detail(rows)
    assert d["certain"] is True, d
    assert d["counted"] == 2 and not d["unchecked"] and not d["dropped"], d
    rows.append(receipt.expense_row(receipt.check(receipt.parse(SHORT))))
    d = receipt.sheet_total_detail(rows)
    assert d["certain"] is False, d
    assert [r["vendor"] for r in d["unchecked"]] == ["Cafe Mocha"], d
    assert d["counted"] == 3, d
    assert receipt.sheet_total(rows) == (d["total"], False)


# ---- the answer to "what did I spend" --------------------------------

def test_the_expense_total_names_a_row_it_leaves_out(tmp_path):
    out, app = _sheet(tmp_path, [CLEAN, SHORT])
    m = re.search(r"Sheet written to: (\S+\.csv)", out)
    import asyncio
    ctx = tools.ToolContext(app.cfg, app.store)
    answer = asyncio.run(tools.run_tool(
        "expense_total", {"sheet": m.group(1)}, ctx, app))
    assert "1,240.00 INR" in answer, answer
    assert "Not included (1 row(s))" in answer, answer
    assert "Cafe Mocha" in answer, answer
    assert "600.00" not in answer.split("Not included")[0], answer
