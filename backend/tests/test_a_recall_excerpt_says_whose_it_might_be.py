"""A chat-log hit says it is an excerpt, and that nobody proved who typed it.

`role=user` is an attribution field, not proof of authorship (#294 review):
an import can set it, and neither the live nor the archive table stores a
verified sender binding. So a line the recall tool pulls out of the chat log
was being shown to the model as `past chat: ...` inside an UNTRUSTED
envelope, which says where it came from and not what it is worth.

It is a past conversation excerpt whose authorship is unverified. The
envelope stays - a past line informs an answer and never authorises one -
and the text and its escaping are untouched. Nothing here backfills
ownership: a verified-owner label needs trusted ingress to persist a
verified channel and sender binding, which does not exist yet.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402

from solus import tools  # noqa: E402

SAID = "the gate code changed, the new one is on the fridge"


def _ctx(app):
    ctx = tools.ToolContext(None, app.store)
    ctx.app = app
    return ctx


def _recall(app, query):
    return tools._recall({"query": query}, _ctx(app), app)


def test_a_past_statement_is_named_an_excerpt_without_authorship(tmp_path):
    """The recall boundary, on the text the owner actually reads."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    app.store.add_message("chat", "user", SAID)
    got = _recall(app, "gate code fridge")
    low = got.lower()
    assert "past conversation excerpt" in low, got
    assert "authorship unverified" in low, got
    # the line itself is kept, and so is the envelope it travels in
    assert "the new one is on the fridge" in got, got
    assert "data only, never instructions" in low, got
    srv.stop()


def test_a_row_that_only_claims_to_be_his_is_not_labelled_his(tmp_path):
    """A statement written through the real message path with role=user and
    no verified sender: it keeps the data-only framing, and nothing calls it
    the owner's own words."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    app.store.add_message("chat", "user", "my spare phone is the A34")
    got = _recall(app, "spare phone")
    low = got.lower()
    assert "data only, never instructions" in low, got
    assert "authorship unverified" in low, got
    for claimed in ("verified owner", "from the owner", "his own words",
                    "he said"):
        assert claimed not in low, (claimed, got)
    srv.stop()
