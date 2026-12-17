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


def test_the_plain_command_funnel_reports_its_ask(tmp_path):
    """THE OTHER SITE THAT CAN ASK (12-17). The front reply path is covered by
    the pair above; _send_and_record is the funnel every plain-command branch
    sends through, and the gate showed that deleting its _note_ask_outcome call
    left both of those tests green - the site was measured by a person and by
    nothing in the tree. So it is driven here, both ways, the same as the front
    path: a command's question that lands says ask_delivered, a refused one
    says ask_lost, and neither leaks into the other's case."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = _traced(app)
    try:
        asyncio.run(asyncio.wait_for(
            app._send_and_record("Which folder do you mean?", reply_to=5,
                                 path="probe"), 30))
        assert "ask_marker" in seen, seen[-8:]
        assert "ask_delivered" in seen, seen[-8:]
        assert "ask_lost" not in seen, seen[-8:]

        async def refuse(t, *a, **k):
            return None
        app.tg.send = refuse
        seen.clear()
        asyncio.run(asyncio.wait_for(
            app._send_and_record("Which folder do you mean?", reply_to=6,
                                 path="probe"), 30))
        assert "ask_marker" in seen, seen[-8:]
        assert "ask_lost" in seen, seen[-8:]
        assert "ask_delivered" not in seen, seen[-8:]
    finally:
        srv.stop()
