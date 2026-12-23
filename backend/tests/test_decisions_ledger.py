"""VISION rule 44: a decision is kept as a ledger entry - the decision, why,
when and the message it came from - not as a remembered impression of what
was decided. A later decision on the same thing supersedes the old one, and
both are kept."""
from test_core import make_app, run

MAC = ("decision: buy the 80k MacBook | about laptop | because the battery "
       "matters most")
DELL = "decision: buy the Dell XPS | about laptop | because it is cheaper"


def _app(tmp_path, lines, front=None):
    app, srv = make_app(tmp_path, {"front": front or ["ok"]})
    answers = list(lines)

    async def extract(text, **kw):
        return {"content": answers.pop(0) if answers else "NOTHING"}
    app._auto_remember_call = extract
    return app, srv


def _decisions(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT * FROM decisions ORDER BY id").fetchall()]


def test_a_stated_decision_leaves_a_ledger_row(tmp_path):
    app, srv = _app(tmp_path, [MAC])
    try:
        run(app._auto_remember(
            "let's go with the 80k MacBook, the battery matters most",
            msg_id=7))
        rows = _decisions(app)
        assert len(rows) == 1, rows
        r = rows[0]
        assert r["decision"] == "buy the 80k MacBook"
        assert r["why"] == "the battery matters most"
        assert r["made_at"] and r["source_message_id"] == 7
        mem = [x[0] for x in app.store.db.execute(
            "SELECT text FROM memory").fetchall()]
        assert not any("MacBook" in m for m in mem), mem
    finally:
        srv.stop()


def test_a_later_decision_supersedes_and_keeps_the_old_one(tmp_path):
    app, srv = _app(tmp_path, [MAC, DELL])
    try:
        run(app._auto_remember(
            "let's go with the 80k MacBook, the battery matters most",
            msg_id=7))
        run(app._auto_remember(
            "actually let's buy the Dell XPS, it is cheaper", msg_id=9))
        rows = _decisions(app)
        assert len(rows) == 2, rows
        assert rows[0]["superseded_by"] == rows[1]["id"]
        assert rows[1]["superseded_by"] is None
    finally:
        srv.stop()


def test_what_did_we_decide_is_answered_from_the_ledger(tmp_path):
    app, srv = _app(tmp_path, [MAC], front=[
        {"content": "You decided the 80k MacBook, because the battery "
                    "matters most."}])
    try:
        run(app._auto_remember(
            "let's go with the 80k MacBook, the battery matters most",
            msg_id=7))
        run(app.handle({"text": "what did we decide about the laptop?",
                        "message_id": 8}))
        system = "\n".join(str(m.get("content") or "")
                           for body in srv.requests
                           for m in body.get("messages", [])
                           if m.get("role") == "system")
        assert "Decision on" in system and "80k MacBook" in system, \
            system[-1500:]
        assert "because the battery matters most" in system
        assert "his message #7" in system
    finally:
        srv.stop()


def test_a_question_records_no_decision(tmp_path):
    app, srv = _app(tmp_path, [MAC])
    try:
        run(app._auto_remember("should we go with the MacBook?", msg_id=3))
        assert _decisions(app) == []
    finally:
        srv.stop()


def test_a_decision_not_in_his_words_is_not_recorded(tmp_path):
    app, srv = _app(tmp_path, ["decision: sell the car | about car"])
    try:
        run(app._auto_remember(
            "let's go with the 80k MacBook, the battery matters most",
            msg_id=7))
        assert _decisions(app) == []
    finally:
        srv.stop()
