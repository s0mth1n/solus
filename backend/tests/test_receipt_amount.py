"""The money's name on an Indian bill: "Rs. 500.00" is 500.00 rupees.

Live 12-16: five receipts read, and two of the rows said the amount was
"Rs. 415.00" with the currency "Rs.". The figure then could not be parsed,
so the total was "not checkable" for a receipt that plainly printed 415.00,
and the currency column held a symbol that is not a currency.

The forms pinned here are the ones an Indian bill actually prints: "Rs.",
"Rs", "INR", the rupee sign, and "Rs." after the number. A symbol becomes
the code it stands for, and it never reaches the currency column. Nothing
else about the sheet changes, and a currency is never invented from a figure.
"""

import json
import os
import re

import pytest

from test_core import make_app
from stick import receipt, tools

CLEAN = {
    "vendor": "Saffron Kitchen", "date": "14/12/2026", "currency": "INR",
    "total": "1,240.00",
    "lines": [{"label": "Butter chicken", "amount": "1,240.00",
               "confident": True}],
    "unread": [], "notes": [],
}


def _app(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app._extra_tools = []
    app._wire_modules()
    return app, srv


def _read(tmp_path, reading, name="receipt.png"):
    app, srv = _app(tmp_path)
    path = tmp_path / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    old = receipt._see

    async def fake(app_, data):
        return json.dumps(reading)
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "read_receipt", {"path": str(path)}, ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    return out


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


def _rows(out):
    m = re.search(r"Sheet written to: (\S+\.csv)", out)
    assert m, out
    import csv
    with open(m.group(1), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---- the forms ---------------------------------------------------------

@pytest.mark.parametrize("printed", [
    "Rs. 500.00", "Rs 500.00", "INR 500.00", "₹500.00", "500.00 Rs.",
    "Rs.500.00", "Rs 500",
])
def test_every_way_an_indian_bill_writes_rupees(printed):
    rec = receipt.parse({"vendor": "Pune Metro", "date": "14/12/2026",
                         "currency": "", "total": printed,
                         "lines": [{"label": "Recharge",
                                    "amount": printed, "confident": True}]})
    assert rec.currency == "INR", (printed, rec.currency)
    assert not re.search(r"[A-Za-z₹]", rec.total), rec.total
    assert rec.total.replace(",", "") in ("500.00", "500"), rec.total
    receipt.check(rec)
    assert rec.adds_up == "yes", (printed, rec.adds_up)


def test_the_currency_field_holding_rs_is_inr(tmp_path):
    out = _read(tmp_path, {"vendor": "Pune Metro", "date": "14/12/2026",
                           "currency": "Rs.", "total": "Rs. 500.00",
                           "lines": [], "unread": [], "notes": []})
    assert "Total: 500.00 INR" in out, out
    assert "Rs." not in out, out


def test_a_figure_in_the_currency_field_is_not_a_currency(tmp_path):
    rec = receipt.parse({"vendor": "Cafe", "currency": "500.00",
                         "total": "500.00", "lines": []})
    assert rec.currency == "", rec.currency


def test_no_currency_is_invented_when_the_bill_names_none(tmp_path):
    out = _read(tmp_path, {"vendor": "Cafe Mocha", "date": "10/12/2026",
                           "currency": "", "total": "600.00",
                           "lines": [], "unread": [], "notes": []})
    assert "(no currency printed)" in out, out
    assert "INR" not in out, out


# ---- the sheet --------------------------------------------------------

def test_the_sheet_gets_the_amount_and_inr_not_the_symbol(tmp_path):
    reading = {"vendor": "Apollo Chemist", "date": "15/12/2026",
               "currency": "Rs.", "total": "Rs. 415.00",
               "lines": [{"label": "Paracetamol", "amount": "Rs. 45.00",
                          "confident": True},
                         {"label": "Syrup", "amount": "Rs. 370.00",
                          "confident": True}],
               "unread": [], "notes": []}
    out, _app_ = _sheet(tmp_path, [reading])
    row = _rows(out)[0]
    assert row["amount"] == "415.00", row
    assert row["currency"] == "INR", row
    assert row["currency_source"] == "printed", row
    assert row["status"] == "ok", row
    assert "Rs" not in row["currency"], row


def test_rs_never_reaches_the_currency_column(tmp_path):
    readings = [
        {"vendor": "Pune Metro Card", "date": "14/12/2026", "currency": "Rs.",
         "total": "Rs. 500.00", "lines": [], "unread": [], "notes": []},
        {"vendor": "Shree Kirana Store", "date": "15/12/2026",
         "currency": "₹", "total": "₹ 830.00", "lines": [], "unread": [],
         "notes": []},
        {"vendor": "Saffron Kitchen", "date": "14/12/2026",
         "currency": "INR", "total": "1,240.00", "lines": [], "unread": [],
         "notes": []},
    ]
    out, _app_ = _sheet(tmp_path, readings)
    rows = _rows(out)
    assert len(rows) == 3, rows
    for r in rows:
        assert r["currency"] == "INR", r
        assert "Rs" not in r["currency"], r
    assert {r["vendor"]: r["amount"] for r in rows} == {
        "Pune Metro Card": "500.00", "Shree Kirana Store": "830.00",
        "Saffron Kitchen": "1,240.00"}, rows


def test_a_foreign_bill_keeps_its_own_currency_and_convention(tmp_path):
    euro = {"vendor": "Trattoria Roma", "date": "12.12.2026",
            "currency": "€", "total": "1.234,56",
            "lines": [{"label": "Cena", "amount": "1.234,56",
                       "confident": True}], "unread": [], "notes": []}
    dollar = {"vendor": "Blue Bottle", "date": "13/12/2026",
              "currency": "$", "total": "$18.50",
              "lines": [{"label": "Coffee", "amount": "$18.50",
                         "confident": True}], "unread": [], "notes": []}
    out, _app_ = _sheet(tmp_path, [euro, dollar])
    rows = _rows(out)
    by_vendor = {r["vendor"]: r for r in rows}
    assert by_vendor["Trattoria Roma"]["currency"] == "EUR", rows
    assert by_vendor["Trattoria Roma"]["amount"] == "1.234,56", rows
    assert by_vendor["Blue Bottle"]["currency"] == "USD", rows
    assert by_vendor["Blue Bottle"]["amount"] == "18.50", rows


def test_a_rupee_figure_can_be_checked_again(tmp_path):
    """Before this, "Rs. 415.00" was unparseable, so a receipt whose lines
    added up perfectly was reported as "total not checkable"."""
    reading = {"vendor": "Apollo Chemist", "date": "15/12/2026",
               "currency": "Rs.", "total": "Rs. 415.00",
               "lines": [{"label": "Paracetamol", "amount": "Rs. 45.00",
                          "confident": True},
                         {"label": "Syrup", "amount": "Rs. 370.00",
                          "confident": True}],
               "unread": [], "notes": []}
    out = _read(tmp_path, reading)
    assert "The lines add up to the printed total." in out, out
    assert "not checkable" not in out, out
