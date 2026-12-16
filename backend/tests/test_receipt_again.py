"""The same photo in a later turn is the same receipt, and the sheet says so.

Live 12-16: sending the same photo again in a later turn already landed on
one row ("seen 2 times, counted once"), but the only sign of it was a bracket
inside that row. What is pinned here: the sheet says in a sentence that the
receipt came twice, names it, and states that nothing was added twice - and a
second photo of the same bill is still one expense, not two.
"""

import json

from test_core import make_app
from solus import receipt, tools

CLEAN = {
    "vendor": "Saffron Kitchen", "date": "14/12/2026", "currency": "INR",
    "total": "1,240.00",
    "lines": [{"label": "Butter chicken", "amount": "1,240.00",
               "confident": True}], "unread": [], "notes": [],
}


def _app(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app._extra_tools = []
    app._wire_modules()
    return app, srv


def test_the_same_photo_again_is_one_expense_and_says_so(tmp_path):
    app, srv = _app(tmp_path)
    p = tmp_path / "r.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    old = receipt._see

    async def fake(app_, data):
        return json.dumps(CLEAN)
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        first = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(p)], "name": "dec"}, ctx, app))
        second = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(p)], "name": "dec"}, ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    assert "sent more than once" not in first, first
    assert "1 receipt(s) were sent more than once" in second, second
    assert "Saffron Kitchen 1,240.00" in second, second
    assert "Nothing was added twice" in second, second
    assert "1 receipt(s), in date order, total 1,240.00" in second, second


def test_two_photos_of_one_bill_stay_one_expense(tmp_path):
    app, srv = _app(tmp_path)
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    for p in (a, b):
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    old = receipt._see

    async def fake(app_, data):
        return json.dumps(CLEAN)
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "expense_sheet", {"paths": [str(a), str(b)], "name": "dec"},
            ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    assert "1 receipt(s), in date order, total 1,240.00" in out, out
    assert "seen 2 times, counted once" in out, out
    assert "Nothing was added twice" in out, out
