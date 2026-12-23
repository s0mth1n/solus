"""VISION rule 32: a question, a tag question included, never writes to
memory. "the boiler service is on Tuesday, isn't it" has no "?" and opens with
"the", so the guard let it through and the extractor could store as his fact
what he was asking about."""
from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": ["hi"]})

    async def extract(text):
        return {"content": "fact: the boiler service is on Tuesday"}
    app._auto_remember_call = extract
    return app, srv


def _rows(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT text FROM memory").fetchall()]


def test_a_tag_question_without_a_question_mark_never_writes(tmp_path):
    app, srv = _app(tmp_path)
    try:
        for q in ("the boiler service is on Tuesday, isn't it",
                  "the boiler service is on Tuesday, right",
                  "the plumber comes at 9, doesn't he"):
            run(app._auto_remember(q))
        assert _rows(app) == [], _rows(app)
    finally:
        srv.stop()


def test_a_tag_question_with_a_mark_never_writes(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._auto_remember("the boiler service is on Tuesday, isn't it?"))
        assert _rows(app) == []
    finally:
        srv.stop()


def test_a_statement_with_a_comma_still_writes(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._auto_remember(
            "the boiler service is on Tuesday, the plumber said so"))
        assert any("Tuesday" in r for r in _rows(app)), _rows(app)
    finally:
        srv.stop()


def test_remember_in_question_clothing_still_writes(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._auto_remember(
            "can you remember the boiler service is on Tuesday?"))
        assert any("Tuesday" in r for r in _rows(app)), _rows(app)
    finally:
        srv.stop()
