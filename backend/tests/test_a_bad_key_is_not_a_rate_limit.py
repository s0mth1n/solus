"""A key that was rejected, or an account that is out of credit, is not a
rate limit.

Measured at main `72e472dc` (issues #62 and #59), one provider, every front
call answered with a status:

    provider answers 403 -> "m1 is still rate-limited, back in about 240 min."
                            "All my models are rate-limited right now - this
                             answers itself as soon as one frees up."
    provider answers 402 -> the same two lines

Both are false in the one way that costs him something: a rejected key never
frees up and a spent account does not refill, so the wait named is a clock
that changes nothing and the thing that would fix it - replace the key, top
up the account - is never said. The product knew: `llm._down_reason` said
"bad API key, disabled" on the same turn.

What must not change: 429 is a rate limit and keeps its two lines, and a 404
is a rejected request and keeps `_reject_line`'s sentence.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402

def _trouble_line(reasons):
    """Imported here, not at module level: with the fix gone the tests have
    to fail one by one, not the whole file fail to collect."""
    from solus.agent import _trouble_line as f
    return f(reasons)

RATE_LIMIT = ("rate-limited", "answers itself")


def _said(tmp_path, status):
    app, srv = make_app(tmp_path, {"front": [{"status": status}]})
    try:
        asyncio.run(app.handle({"text": "hello there", "message_id": 7}))
    finally:
        srv.stop()
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _joined(texts):
    return " ".join(texts).lower()


def test_a_rejected_key_is_not_called_a_rate_limit(tmp_path):
    texts = _said(tmp_path, 403)
    said = _joined(texts)
    assert texts, "nothing was sent"
    for wrong in RATE_LIMIT:
        assert wrong not in said, texts
    assert "key" in said and "replaced" in said, texts
    assert "p1" in said, texts          # which entry is set up wrong


def test_an_account_out_of_credit_is_not_called_a_rate_limit(tmp_path):
    texts = _said(tmp_path, 402)
    said = _joined(texts)
    assert texts, "nothing was sent"
    for wrong in RATE_LIMIT:
        assert wrong not in said, texts
    assert "credit" in said and "topped up" in said, texts


def test_a_rate_limit_keeps_its_own_two_lines(tmp_path):
    texts = _said(tmp_path, 429)
    said = _joined(texts)
    assert "rate-limited" in said, texts
    assert "answers itself" in said, texts


def test_a_rejected_request_keeps_its_rejection_line(tmp_path):
    texts = _said(tmp_path, 404)
    assert any("rejected that request" in t.lower() for t in texts), texts


# ---------- the mapping itself ----------

def test_a_parked_bad_key_maps_to_the_key_sentence():
    line = _trouble_line({"p1": "bad API key, disabled"})
    assert "replaced" in line and "p1" in line


def test_a_parked_billing_entry_maps_to_the_credit_sentence():
    line = _trouble_line({"p1": "quota/billing, disabled 4h"})
    assert "credit" in line and "topped up" in line


def test_a_rate_limit_maps_to_nothing():
    assert _trouble_line({"p1": "429 for 60s: slow down"}) == ""
    assert _trouble_line({"p1": "daily cap, back at UTC midnight"}) == ""
    # the provider's own words are never read for "quota": a per-minute quota
    # is a wait, and calling it a top-up would be the same defect reversed
    assert _trouble_line({"p1": "429 for 30s: quota exceeded per minute"}) == ""
