"""A composed question and a question that reached him are two facts.

The compose-time event (ask_marker) says the product wrote a question. It never
said the question arrived, so on a refused send the record could not tell "he
was asked" from "we composed a question and it never went" - the same lie as a
row written before the send.
"""
import asyncio

from test_core import make_app


def _traced(app):
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    return seen


def test_a_question_that_landed_says_so(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Which folder?"}]})
    seen = _traced(app)
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "open the docs folder", "message_id": 1}), 30))
        assert "ask_marker" in seen, seen[-10:]
        assert "ask_delivered" in seen, seen[-10:]
        assert "ask_lost" not in seen, seen[-10:]
    finally:
        srv.stop()


def test_a_question_that_never_went_says_that_instead(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Which folder?"}]})
    seen = _traced(app)

    async def refuse(t, *a, **k):
        return None                 # the real transport's failure value

    app.tg.send = refuse
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "open the docs folder", "message_id": 2}), 30))
        assert "ask_marker" in seen, seen[-10:]
        assert "ask_lost" in seen, seen[-10:]
        assert "ask_delivered" not in seen, seen[-10:]
    finally:
        srv.stop()
