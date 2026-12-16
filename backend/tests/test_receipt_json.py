"""Prose is not a reading: one more ask, then the honest line.

Live 12-16, five receipts in one turn: two of them came back as a sentence
about the receipt instead of the JSON that was asked for, and both were
dropped as unread - "the reading did not come back as JSON". The call itself
succeeded, so nothing else in the lane retried it, and a photo that read fine
on another ask was lost.

What is pinned here: a non-JSON answer is asked once more, a second prose
answer is the end of it (never a loop), and an answer that says "this is not
a receipt" is believed the first time - that is a reading, not a failure.
"""

import json

import pytest

from test_core import make_app
from solus import receipt, tools
from solus.config import Config

CLEAN = {
    "vendor": "Saffron Kitchen", "date": "14/12/2026", "currency": "INR",
    "total": "1,240.00",
    "lines": [{"label": "Butter chicken", "amount": "1,240.00",
               "confident": True}],
    "unread": [], "notes": [],
}

PROSE = ("I can see a receipt from Saffron Kitchen dated 14/12/2026 for a "
         "total of 1,240.00 rupees.")


class _App:
    """The little of the app that read_bytes touches."""

    def __init__(self, tmp_path):
        self.cfg = Config(telegram_token_env="T", allowed_users=[1],
                          providers=[], data_dir=str(tmp_path))
        self.traced = []

    def trace(self, kind, **kw):
        self.traced.append((kind, kw))


def _run(tmp_path, answers):
    """read_bytes with the vision call answering these, in order."""
    order = list(answers)
    calls = []

    async def fake(app_, data):
        calls.append(1)
        a = order.pop(0)
        return a if isinstance(a, str) else json.dumps(a)
    old = receipt._see
    receipt._see = fake
    app = _App(tmp_path)
    try:
        import asyncio
        rec = asyncio.run(receipt.read_bytes(app, b"\x89PNG\r\n\x1a\n"))
    finally:
        receipt._see = old
    return rec, calls, app


def test_prose_is_asked_once_more_and_the_photo_is_read(tmp_path):
    rec, calls, app = _run(tmp_path, [PROSE, CLEAN])
    assert rec.vendor == "Saffron Kitchen", rec
    assert len(calls) == 2, calls
    assert ("receipt_json_retry", {}) in app.traced, app.traced


def test_prose_twice_is_the_end_of_it(tmp_path):
    rec, calls, _app_ = _run(tmp_path, [PROSE, PROSE])
    assert rec.not_a_receipt, rec
    assert "did not come back as JSON" in rec.not_a_receipt, rec.not_a_receipt
    assert len(calls) == 2, calls


def test_this_is_not_a_receipt_is_believed_the_first_time(tmp_path):
    rec, calls, _app_ = _run(tmp_path, [{"not_a_receipt": True,
                                         "why": "a photo of a dog"}])
    assert rec.not_a_receipt == "a photo of a dog", rec
    assert len(calls) == 1, calls


def test_a_good_reading_is_never_asked_twice(tmp_path):
    rec, calls, _app_ = _run(tmp_path, [CLEAN])
    assert rec.total == "1,240.00", rec
    assert len(calls) == 1, calls


def test_the_retry_is_in_the_receipt_lane_and_says_so(tmp_path):
    """Through the tool: a prose first answer still gives him the receipt."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app._extra_tools = []
    app._wire_modules()
    path = tmp_path / "r.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    order = [PROSE, CLEAN]

    async def fake(app_, data):
        a = order.pop(0)
        return a if isinstance(a, str) else json.dumps(a)
    old = receipt._see
    receipt._see = fake
    try:
        import asyncio
        ctx = tools.ToolContext(app.cfg, app.store)
        out = asyncio.run(tools.run_tool(
            "read_receipt", {"path": str(path)}, ctx, app))
    finally:
        receipt._see = old
        srv.stop()
    assert "Vendor: Saffron Kitchen" in out, out
    assert "could not read" not in out, out
