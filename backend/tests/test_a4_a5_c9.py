from tests.test_fixes import make_app, run
from solus.agent import _one_question as q


def test_a4_third_person_reply_is_rewritten_to_you(tmp_path):
    bad = ("He's got a standing rule: no calls before 11am. He'd probably "
           "prefer to push it to 11 or later.")
    good = ("You've got a standing rule: no calls before 11am. You'd "
            "probably prefer to push it to 11 or later.")
    app, srv = make_app(tmp_path, {"front": [{"content": bad}]})
    seen = []

    async def fake(prompt):
        seen.append(prompt)
        return good
    app._summarize_light = fake
    run(app.handle({"text": "surat wants a 9am call tomorrow, should i "
                            "just take it?", "message_id": 1}))
    texts = [t for k, t in app.tg.sent if k == "text"]
    srv.stop()
    assert texts == [good] and "surat wants a 9am call" in seen[0]


def test_a4_rewrite_that_changes_too_much_is_dropped(tmp_path):
    bad = "He prefers mornings."
    app, srv = make_app(tmp_path, {"front": [{"content": bad}]})

    async def fake(prompt):
        return "x" * 400
    app._summarize_light = fake
    run(app.handle({"text": "hi", "message_id": 1}))
    texts = [t for k, t in app.tg.sent if k == "text"]
    srv.stop()
    assert texts == [bad]


def test_a4_reply_without_he_costs_no_model_call(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Take it at 11."}]})
    called = []

    async def fake(prompt):
        called.append(1)
        return "x"
    app._summarize_light = fake
    run(app.handle({"text": "call at 9?", "message_id": 1}))
    srv.stop()
    assert not called


def test_a5_single_sentence_two_asks_keeps_the_first():
    assert q("Which thing do you mean, and what time tomorrow works?") \
        == "Which thing do you mean?"
    assert q("What do you mean?") == "What do you mean?"
    assert q("Is it the 6pm one and is it for Sam?").endswith("?")


def test_c9_stored_relative_date_carries_its_absolute_date(tmp_path):
    from solus.store import Store
    import time
    from datetime import datetime
    from solus import usage
    st = Store(str(tmp_path))
    ts = datetime(2026, 12, 9, 12, 0, tzinfo=usage.TZ).timestamp() \
        if usage.TZ else time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
    rid = st.remember("fact", "dentist next monday, ugh", source="chat",
                      ts=ts)
    row = st.db.execute("SELECT text FROM memory WHERE id=?",
                        (rid,)).fetchone()[0]
    assert "next monday = Monday 2026-12-14" in row
