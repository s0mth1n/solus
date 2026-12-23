"""A receipt read from a photo: the figures as printed, and what is not
certain said plainly.

Local fixtures only: the vision call is a table of readings, so the suite
never touches a model or the network. What is under test is the part that
must not depend on a model: the arithmetic, the unread marks and the words.
"""

import json
import os
import re

from test_core import make_app
from stick import receipt, tools

CLEAN = {
    "vendor": "Saffron Kitchen",
    "date": "14/12/2026",
    "currency": "INR",
    "total": "1,240.00",
    "lines": [{"label": "Butter chicken", "amount": "780.00",
               "confident": True},
              {"label": "Naan x4", "amount": "160.00", "confident": True},
              {"label": "Delivery", "amount": "300.00", "confident": True}],
    "unread": [], "notes": [],
}

EU = {
    "vendor": "Trattoria Roma",
    "date": "12.12.2026",
    "currency": "EUR",
    "total": "1.234,56",
    "lines": [{"label": "Cena", "amount": "1.100,00", "confident": True},
              {"label": "Vino", "amount": "134,56", "confident": True}],
    "unread": [], "notes": [],
}

SMEARED = {
    "vendor": "Shell",
    "date": "11/12/2026",
    "currency": "INR",
    "total": "2,000.00",
    "lines": [{"label": "Fuel", "amount": "1,8?0.00", "confident": False},
              {"label": "Service", "amount": "150.00", "confident": True}],
    "unread": ["the fuel line is smeared - the third digit is a guess",
               "the bottom of the slip is folded over"],
    "notes": ["printed in a language I do not recognise: Tamil"],
}

SHORT = {
    "vendor": "Cafe Mocha",
    "date": "10/12/2026",
    "currency": "INR",
    "total": "600.00",
    "lines": [{"label": "Coffee", "amount": "250.00", "confident": True},
              {"label": "Cake", "amount": "200.00", "confident": True}],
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
        return json.dumps(reading) if not isinstance(reading, str) else reading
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


# ---- the fields, and the lines that make up the total ----------------

def test_a_clean_receipt_gives_the_fields_and_the_lines(tmp_path):
    out = _read(tmp_path, CLEAN)
    assert "Vendor: Saffron Kitchen" in out, out
    assert "Date: 14/12/2026" in out, out
    assert "Total: 1,240.00 INR" in out, out
    for label, amount in (("Butter chicken", "780.00"), ("Naan x4", "160.00"),
                          ("Delivery", "300.00")):
        assert f"- {label}: {amount} INR" in out, out
    assert "The lines add up to the printed total." in out, out
    assert "not confirmed" not in out, out


def test_a_total_that_does_not_add_up_says_so(tmp_path):
    out = _read(tmp_path, SHORT)
    assert "do not add up" in out, out
    assert "450.00" in out and "600.00" in out, out
    assert "a difference of 150.00" in out, out
    assert "not something I checked" in out, out
    # it is never reported as verified
    assert "add up to the printed total." not in out, out


def test_the_figures_come_back_as_printed_in_their_own_convention(tmp_path):
    out = _read(tmp_path, EU)
    assert "Total: 1.234,56 EUR" in out, out
    assert "- Cena: 1.100,00 EUR" in out, out
    assert "- Vino: 134,56 EUR" in out, out
    # the arithmetic still works in the receipt's convention
    assert "The lines add up to the printed total." in out, out


def test_a_european_difference_is_printed_in_the_receipts_convention(tmp_path):
    bad = dict(EU, total="1.300,00")
    out = _read(tmp_path, bad)
    assert "do not add up" in out, out
    assert "65,44" in out, out          # not 65.44
    assert "65.44" not in out, out


# ---- a figure it could not read is marked, not guessed ---------------

def test_an_unread_line_is_marked_and_the_total_is_not_certain(tmp_path):
    out = _read(tmp_path, SMEARED)
    assert "[unread - my best reading]" in out, out
    assert "1,8?0.00" in out, out
    assert "I cannot check the total" in out, out
    assert "Treat the total as read, not confirmed." in out, out
    # the printed total is still shown, exactly as printed
    assert "Total: 2,000.00 INR" in out, out


def test_what_it_could_not_read_is_named(tmp_path):
    out = _read(tmp_path, SMEARED)
    assert "What I could not read:" in out, out
    assert "smeared" in out, out
    assert "folded over" in out, out
    assert "Tamil" in out, out


# ---- not a receipt at all -------------------------------------------

def test_an_image_that_is_not_a_receipt_says_so_and_guesses_nothing(tmp_path):
    out = _read(tmp_path, {"not_a_receipt": True,
                           "why": "it is a photograph of a dog"})
    assert "could not read this as a receipt" in out, out
    assert "photograph of a dog" in out, out
    assert "Nothing was guessed" in out, out


def test_a_reading_that_is_not_json_guesses_nothing(tmp_path):
    out = _read(tmp_path, "I think the total is about 1200 rupees")
    assert "could not read this as a receipt" in out, out
    assert "nothing to check" in out, out


# ---- the arithmetic, on its own -------------------------------------

def test_the_style_is_read_from_the_figures():
    assert receipt.decimal_style("1.234,56", "1.100,00") == "eu"
    assert receipt.decimal_style("1,234.56", "780.00") == "us"
    assert receipt.decimal_style("12,50") == "eu"
    assert receipt.decimal_style("1240.00") == "us"


def test_a_sum_over_a_guess_is_never_called_a_check():
    rec = receipt.check(receipt.parse(SMEARED))
    assert rec.adds_up == "cannot", rec.adds_up
    assert not rec.certain()


def test_a_missing_total_is_not_invented():
    rec = receipt.check(receipt.parse({"vendor": "X", "lines": [
        {"label": "a", "amount": "10.00", "confident": True}]}))
    assert rec.total == ""
    assert rec.adds_up == "cannot"
    assert "(not read)" in receipt.report(rec)


# ---- several receipts become one sheet -------------------------------

FUEL = {
    "vendor": "Shell Petrol Pump",
    "date": "11/12/2026",
    "currency": "INR",
    "total": "1,800.00",
    "lines": [{"label": "Fuel", "amount": "1,800.00", "confident": True}],
    "unread": [], "notes": [],
}


def _sheet(tmp_path, readings):
    """Receipt photos through the real tool, with the vision call faked."""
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
            "expense_sheet", {"paths": paths, "name": "pune-expenses"},
            ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    return out, app


def test_two_receipts_become_one_sheet_in_date_order(tmp_path):
    out, app = _sheet(tmp_path, [CLEAN, FUEL])
    assert "2 receipt(s), in date order" in out, out
    lines = [ln for ln in out.split("\n") if ln.startswith("- ")]
    assert "Shell Petrol Pump" in lines[0], lines
    assert "Saffron Kitchen" in lines[1], lines
    assert "fuel" in lines[0], lines
    assert "food" in lines[1], lines


def test_the_sheet_file_is_written_and_its_path_given(tmp_path):
    out, app = _sheet(tmp_path, [CLEAN, FUEL])
    m = re.search(r"Sheet written to: (\S+\.csv)", out)
    assert m, out
    path = m.group(1)
    with open(path, encoding="utf-8") as f:
        body = f.read()
    assert body.splitlines()[0] == (
        "date,vendor,amount,currency,currency_source,category,status,note,"
        "seen,duplicate_of,time,part_of"), body
    assert "Shell Petrol Pump" in body and "Saffron Kitchen" in body, body
    assert "1,800.00" in body and "1,240.00" in body, body


def test_an_unread_receipt_stays_in_the_sheet_marked(tmp_path):
    out, app = _sheet(tmp_path, [SMEARED, CLEAN])
    assert "Shell" in out, out
    assert "[check:" in out, out
    assert "unread line" in out, out
    assert "the total is partial" in out, out
    m = re.search(r"Sheet written to: (\S+\.csv)", out)
    with open(m.group(1), encoding="utf-8") as f:
        body = f.read()
    assert "check" in body, body
    assert "unread line" in body, body


def test_a_total_that_did_not_add_up_is_carried_into_the_row(tmp_path):
    out, app = _sheet(tmp_path, [SHORT])
    assert "lines do not add up" in out, out
    assert "[check:" in out, out


def test_the_sheet_is_never_filed_or_sent(tmp_path):
    out, app = _sheet(tmp_path, [CLEAN])
    assert "Nothing was filed, submitted or sent" in out, out
    # THE SENTENCE IS NOT THE FACT (12-19): the rows are. A sheet that was
    # filed or sent and then described as neither would pass the line above.
    for table in ("delivery", "sent_files"):
        n = app.store.db.execute(
            f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
        assert n == 0, (table, n, out)


def test_two_unreadable_receipts_are_two_rows_not_one(tmp_path):
    out, app = _sheet(tmp_path, [{"not_a_receipt": True, "why": "a dog"},
                                 {"not_a_receipt": True, "why": "a cat"}])
    assert "2 receipt(s)" in out, out
    assert "seen 2 times" not in out, out


def test_a_receipt_that_is_not_a_receipt_is_a_marked_row(tmp_path):
    out, app = _sheet(tmp_path, [{"not_a_receipt": True, "why": "a dog"}])
    assert "not read as a receipt" in out, out
    assert "[check:" in out, out
    assert "1 receipt(s)" in out, out


# ---- the same receipt twice ------------------------------------------

def test_the_same_receipt_twice_is_one_row_and_says_so(tmp_path):
    out, app = _sheet(tmp_path, [CLEAN, CLEAN])
    assert "1 receipt(s)" in out, out
    assert "seen 2 times, counted once" in out, out
    assert "total 1,240.00" in out, out
    m = re.search(r"Sheet written to: (\S+\.csv)", out)
    with open(m.group(1), encoding="utf-8") as f:
        body = f.read()
    assert body.count("Saffron Kitchen") == 1, body
    assert ",2," in body, body


def test_the_same_shop_on_a_different_day_stays_two_rows(tmp_path):
    other = dict(FUEL, date="12/12/2026")
    out, app = _sheet(tmp_path, [FUEL, other])
    assert "2 receipt(s)" in out, out
    lines = [ln for ln in out.split("\n") if ln.startswith("- ")]
    assert sum("Shell Petrol Pump" in ln for ln in lines) == 2, lines
    assert "[check:" not in out, out


def test_the_same_shop_for_another_amount_stays_two_rows(tmp_path):
    other = dict(FUEL, total="1,900.00",
                 lines=[{"label": "Fuel", "amount": "1,860.00",
                         "confident": True},
                        {"label": "Service charge", "amount": "40.00",
                         "confident": True}])
    out, app = _sheet(tmp_path, [FUEL, other])
    assert "2 receipt(s)" in out, out
    assert "[check:" not in out, out


def test_a_total_read_a_hair_differently_is_flagged_not_dropped(tmp_path):
    other = dict(FUEL, total="1,795.00",     # a misread digit, same receipt
                 lines=[{"label": "Fuel", "amount": "1,755.00",
                         "confident": True},
                        {"label": "Service charge", "amount": "40.00",
                         "confident": True}])
    out, app = _sheet(tmp_path, [FUEL, other])
    assert "2 receipt(s)" in out, out
    assert "possible duplicate" in out, out
    assert "differ by a hair" in out, out
    m = re.search(r"Sheet written to: (\S+\.csv)", out)
    with open(m.group(1), encoding="utf-8") as f:
        body = f.read()
    assert "1,795.00" in body, body
    assert "check" in body, body
    assert "the total is partial" in out, out


def test_a_second_call_updates_the_same_sheet_instead_of_a_new_file(tmp_path):
    app, srv = _app(tmp_path)
    p1, p2 = tmp_path / "a.png", tmp_path / "b.png"
    for p in (p1, p2):
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    old = receipt._see
    answers = [json.dumps(FUEL), json.dumps(CLEAN)]

    async def fake(app_, data):
        return answers.pop(0)
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        first = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(p1)], "name": "december"},
            ctx, app))
        second = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(p2)], "name": "december"},
            ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    assert "Sheet written to:" in first, first
    assert "Sheet written to:" in second, second
    path1 = re.search(r"Sheet written to: (\S+\.csv)", first).group(1)
    path2 = re.search(r"Sheet written to: (\S+\.csv)", second).group(1)
    assert path1 == path2, (path1, path2)
    assert "already existed and was updated in place" in second, second
    with open(path2, encoding="utf-8") as f:
        body = f.read()
    assert "Shell Petrol Pump" in body and "Saffron Kitchen" in body, body
    sheets = [p for p in os.listdir(app.cfg.data_dir) if p.endswith(".csv")]
    assert len(sheets) == 1, sheets


# ---- the sheet answers a question about money ------------------------

def _sheet_file(tmp_path, rows):
    """A sheet on disk with these rows, written the way the tool writes it."""
    path = tmp_path / "expenses.csv"
    receipt.write_sheet(rows, str(path))
    return str(path)


def _total(tmp_path, rows, **args):
    app, srv = _app(tmp_path)
    path = _sheet_file(tmp_path, rows)
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        return asyncio.run(tools.run_tool(
            "expense_total", dict({"sheet": path}, **args), ctx, app))
    finally:
        srv.stop()


def _row(**kw):
    base = {"key": 0, "date": "14/12/2026", "vendor": "Saffron Kitchen",
            "amount": "1,240.00", "currency": "INR", "category": "food",
            "status": "ok", "note": "", "seen": 1, "duplicate_of": ""}
    base.update(kw)
    return base


def test_a_months_gast_totals_from_the_sheet_with_its_count(tmp_path):
    rows = [_row(), _row(date="12/12/2026", vendor="Shell",
                         amount="1,800.00", category="fuel")]
    out = _total(tmp_path, rows, month="December 2026")
    assert "3,040.00 INR across 2 receipt(s)" in out, out
    assert "Sum: 1,240.00 + 1,800.00 = 3,040.00 INR." in out, out


def test_a_category_total_counts_only_that_category(tmp_path):
    rows = [_row(), _row(date="12/12/2026", vendor="Shell",
                         amount="1,800.00", category="fuel")]
    out = _total(tmp_path, rows, category="fuel")
    assert "1,800.00 INR across 1 receipt(s)" in out, out
    assert "Saffron" not in out, out


def test_two_currencies_are_never_summed_into_one_number(tmp_path):
    rows = [_row(), _row(date="12/12/2026", vendor="Trattoria",
                         amount="1.234,56", currency="EUR",
                         category="food")]
    out = _total(tmp_path, rows, month="December")
    assert "1,240.00 INR" in out, out
    assert "1.234,56 EUR" in out, out
    assert "Each currency is its own total" in out, out
    assert "2474" not in out, out


def test_the_answer_names_what_it_could_not_include(tmp_path):
    rows = [_row(),
            _row(date="12/12/2026", vendor="Shell", amount="1,800.00",
                 status="check", note="lines do not add up"),
            _row(date="13/12/2026", vendor="Cafe", amount="", status="check",
                 note="no total was read"),
            _row(date="15/12/2026", vendor="Bookshop", currency="",
                 amount="500.00", status="check",
                 note="unread line: total")]
    out = _total(tmp_path, rows, month="December")
    assert "1,240.00 INR across 1 receipt(s)" in out, out
    assert "Not included (3 row(s))" in out, out
    assert "lines do not add up" in out, out
    assert "no total was read" in out, out
    assert "no currency printed" in out, out


def test_a_month_with_no_receipts_says_so(tmp_path):
    out = _total(tmp_path, [_row()], month="March 2026")
    assert "no receipts in that period" in out, out
    assert "Nothing was added up" in out, out


def test_a_sheet_that_does_not_exist_names_the_file_it_looked_for(tmp_path):
    app, srv = _app(tmp_path)
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "expense_total", {"month": "December", "name": "december"},
            ctx, app))
    finally:
        srv.stop()
    assert "no expense sheet at" in out, out
    assert "december.csv" in out, out


def test_the_total_shows_the_sum_it_did_in_the_receipts_convention(tmp_path):
    rows = [_row(amount="1.100,00", currency="EUR"),
            _row(date="12/12/2026", vendor="Bar", amount="134,56",
                 currency="EUR")]
    out = _total(tmp_path, rows, month="December")
    assert "Sum: 134,56 + 1.100,00 = 1.234,56 EUR." in out, out


# ---- the missing currency -------------------------------------------

NOCUR = {
    "vendor": "Cafe Mocha",
    "date": "10/12/2026",
    "currency": "",
    "total": "600.00",
    "lines": [{"label": "Coffee", "amount": "400.00", "confident": True},
              {"label": "Cake", "amount": "200.00", "confident": True}],
    "unread": [], "notes": [],
}

ITALIAN = {
    "vendor": "Trattoria Roma",
    "date": "09/12/2026",
    "currency": "",
    "total": "90.00",
    "lines": [{"label": "Cena", "amount": "90.00", "confident": True}],
    "unread": [], "notes": ["printed in Italian"],
}


def _run(tmp_path, reading, **args):
    app, srv = _app(tmp_path)
    p = tmp_path / "r.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    old = receipt._see

    async def fake(app_, data):
        return json.dumps(reading)
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "expense_sheet", dict({"paths": [str(p)], "name": "december"},
                                  **args), ctx, app))
        return out, app, ctx
    finally:
        receipt._see = old
        srv.stop()


def test_a_receipt_with_no_currency_is_asked_about_once(tmp_path):
    out, app, ctx = _run(tmp_path, NOCUR)
    assert "What currency was the Cafe Mocha receipt" in out, out
    assert "One word - INR, EUR, USD" in out, out
    rows = tools._sheet_rows(os.path.join(app.cfg.data_dir, "december.csv"))
    assert rows[0]["currency"] == "", rows


def test_his_answer_is_remembered_and_the_next_one_needs_no_ask(tmp_path):
    app, srv = _app(tmp_path)
    p = tmp_path / "r.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    old = receipt._see
    answers = [json.dumps(NOCUR), json.dumps(NOCUR)]

    async def fake(app_, data):
        return answers.pop(0)
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        first = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(p)], "name": "december"},
            ctx, app))
        assert "What currency was the Cafe Mocha" in first, first
        answer = asyncio.run(tools.run_tool(
            "receipt_currency", {"vendor": "Cafe Mocha", "currency": "INR",
                                 "name": "december"}, ctx, app))
        assert "Remembered: Cafe Mocha receipts are in INR" in answer, answer
        assert "your answer, not read from the receipt" in answer, answer
        second = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(p)], "name": "december"},
            ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    assert "What currency was the Cafe Mocha" not in second, second
    assert "with the currency you gave" in second, second
    rows = tools._sheet_rows(os.path.join(app.cfg.data_dir, "december.csv"))
    assert rows[0]["currency"] == "INR", rows
    assert rows[0]["currency_source"] == "his answer", rows


def test_a_currency_only_implied_is_offered_and_never_applied(tmp_path):
    out, app, ctx = _run(tmp_path, ITALIAN)
    assert "it looks like EUR because" in out, out
    assert "I have not applied it" in out, out
    rows = tools._sheet_rows(os.path.join(app.cfg.data_dir, "december.csv"))
    assert rows[0]["currency"] == "", rows


def test_a_printed_currency_is_never_overwritten_by_a_correction(tmp_path):
    app, srv = _app(tmp_path)
    path = os.path.join(app.cfg.data_dir, "december.csv")
    receipt.write_sheet([
        {"key": 0, "date": "10/12/2026", "vendor": "Cafe Mocha",
         "amount": "600.00", "currency": "INR", "currency_source": "printed",
         "category": "food", "status": "ok", "note": "", "seen": 1,
         "duplicate_of": ""}], path)
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "receipt_currency", {"vendor": "Cafe Mocha", "currency": "EUR",
                                 "name": "december"}, ctx, app))
    finally:
        srv.stop()
    assert "No row in" in out, out
    assert "printed currencies are never overwritten" in out, out
    rows = tools._sheet_rows(path)
    assert rows[0]["currency"] == "INR", rows


def test_correcting_a_wrong_answer_fixes_the_rows_it_was_applied_to(tmp_path):
    app, srv = _app(tmp_path)
    path = os.path.join(app.cfg.data_dir, "december.csv")
    receipt.write_sheet([
        {"key": 0, "date": "10/12/2026", "vendor": "Cafe Mocha",
         "amount": "600.00", "currency": "INR", "currency_source":
         "his answer", "category": "food", "status": "ok", "note": "",
         "seen": 1, "duplicate_of": ""}], path)
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "receipt_currency", {"vendor": "Cafe Mocha", "currency": "USD",
                                 "name": "december"}, ctx, app))
    finally:
        srv.stop()
    assert "1 row(s) in" in out and "updated to USD" in out, out
    rows = tools._sheet_rows(path)
    assert rows[0]["currency"] == "USD", rows
    assert rows[0]["currency_source"] == "his answer", rows


def test_the_totals_say_which_rows_carry_a_printed_currency_and_which_his(
        tmp_path):
    rows = [_row(currency_source="printed"),
            _row(date="12/12/2026", vendor="Shell", amount="1,800.00",
                 currency="INR", currency_source="his answer")]
    out = _total(tmp_path, rows, month="December")
    assert "1 row(s) with the currency printed on the receipt" in out, out
    assert "1 row(s) with the currency you gave" in out, out


# ---- the same bill, and two bills that look alike --------------------

def _same_shop_day(**kw):
    base = dict(FUEL, date="11/12/2026 08:15")
    base.update(kw)
    return base


def test_a_rephotograph_matches_even_when_the_reading_differs(tmp_path):
    """Cropped, dimmed, rotated or shot from another angle: the pixels
    change, the printed facts do not."""
    a = _same_shop_day()
    b = _same_shop_day(vendor="  shell   PETROL pump ",
                       date="11/12/2026")
    out, app = _sheet(tmp_path, [a, b])
    assert "1 receipt(s)" in out, out
    assert "seen 2 times, counted once" in out, out
    assert "1,800.00" in out, out


def test_two_bills_from_one_shop_on_one_day_stay_two_rows_and_show_why(
        tmp_path):
    first = _same_shop_day()
    second = _same_shop_day(
        date="11/12/2026 17:40", total="2,300.00",
        lines=[{"label": "Diesel", "amount": "2,260.00", "confident": True},
               {"label": "Car wash", "amount": "40.00", "confident": True}])
    out, app = _sheet(tmp_path, [first, second])
    assert "2 receipt(s)" in out, out
    assert "second bill from the same shop the same day" in out, out
    assert "time 08:15 vs 17:40" in out, out
    assert "total 1,800.00 vs 2,300.00" in out, out
    assert "diesel" in out.lower(), out


def test_two_bills_with_the_same_total_and_lines_are_one_row(tmp_path):
    a = _same_shop_day()
    b = _same_shop_day()
    out, app = _sheet(tmp_path, [a, b])
    assert "1 receipt(s)" in out, out
    assert "seen 2 times, counted once" in out, out


def test_a_second_page_is_attached_not_counted(tmp_path):
    page1 = _same_shop_day(total="3,000.00",
                           lines=[{"label": "Parts", "amount": "3,000.00",
                                   "confident": True}])
    page2 = _same_shop_day(
        date="11/12/2026 08:15", total="1,200.00",
        lines=[{"label": "Labour", "amount": "1,200.00", "confident": True}],
        notes=["Page 2 of 2"])
    out, app = _sheet(tmp_path, [page1, page2])
    assert "second page of the same bill" in out, out
    assert "3,000.00" in out, out


def test_a_pair_that_cannot_be_settled_is_two_rows_and_named_uncertain(
        tmp_path):
    first = _same_shop_day()
    second = _same_shop_day(
        lines=[{"label": "Diesel", "amount": "1,760.00", "confident": True},
               {"label": "Service charge", "amount": "40.00",
                "confident": True}])
    out, app = _sheet(tmp_path, [first, second])
    assert "2 receipt(s)" in out, out
    assert "cannot tell one bill read twice from two bills" in out, out
    assert "[check:" in out, out
