"""One door for "why", answered from what the turn actually did.

"Why did you say that" is about a statement and stick/why.py's record behind
the line answers it. "Why did you do that" is about an action and
stick/receipts.py answers it. He will not keep the two apart, so the entry
point chooses on what the turn did rather than on the verb he used: changes
get the receipts, words alone get the line's record, both get both with the
receipts first.

Nothing here is written by a model at answer time, and the case with no record
of a reason says so instead of guessing one.
"""
from stick import receipts
from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "SCRIPTED"} for _ in range(20)])
    app.cfg.auto_memory = True
    return app, srv


def _say(app, text, mid, **extra):
    item = {"text": text, "message_id": mid}
    item.update(extra)
    run(app.handle(item))


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_a_turn_that_changed_something_is_answered_from_the_receipts(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "always send invoices on fridays", 1)   # a rule: a record
        _say(app, "why did you do that", 2)
        said = _said(app)
        assert "from the records" in said.lower(), said
        assert "send invoices on fridays" in said, said
        assert "(from the" in said, said
        body = [ln for ln in said.splitlines() if ln.startswith("- ")]
        assert body and all("(from the" in ln for ln in body), body
    finally:
        srv.stop()


def test_a_turn_that_only_produced_words_is_answered_from_the_line_record(
        tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "hello there", 1)
        _say(app, "why did you do that", 2)
        said = _said(app)
        assert "That was:" in said, said
        assert "It answered your message" in said, said
        # and it does not invent a cause
        for guess in ("because you", "since you asked", "in order to"):
            assert guess not in said.lower(), said
    finally:
        srv.stop()


def test_a_turn_that_did_both_gives_both_receipts_first(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "always send invoices on fridays", 1)
        _say(app, "why did you do that", 2)
        said = _said(app)
        assert "from the records" in said.lower(), said
        assert "That was:" in said, said
        assert said.index("from the records") < said.index("That was:"), said
    finally:
        srv.stop()


def test_the_thin_case_at_the_receipts_level_says_what_it_has_and_lacks(
        tmp_path):
    """The common case: a turn with no store change. Asked directly of the
    receipts, the answer is the honest thin sentence and no guess."""
    app, srv = _app(tmp_path)
    try:
        _say(app, "hello there", 1)
        said = receipts.say(app.store, getattr(app, "_log_path", ""), 1)
        assert "I have the turn and what it changed" in said, said
        assert "nothing about why" in said, said
        assert "did not record a reason" in said, said
        for guess in ("because you", "since you asked", "in order to"):
            assert guess not in said.lower(), said
    finally:
        srv.stop()


def test_why_with_no_record_at_all_says_so(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _say(app, "why did you do that", 1)
        said = _said(app)
        assert "no record" in said.lower(), said
    finally:
        srv.stop()
