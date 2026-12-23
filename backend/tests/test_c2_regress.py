"""Pinned: C2 changed fact supersedes the old row (regressed @026844a)."""
import tempfile
from stick.store import Store
from stick.agent import _keep_owner_currency


def test_c2_time_change_with_extra_words_supersedes():
    s = Store(tempfile.mkdtemp())
    a = s.remember("fact", "mom's flight lands at 6 pm on Sunday, indigo",
                   source="chat", trust="owner")
    b = s.remember("fact", "mom's flight lands at 7pm on Sunday via Indigo",
                   source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [b] and a != b


def test_different_subject_not_swapped():
    s = Store(tempfile.mkdtemp())
    s.remember("fact", "gym session is at 6am on weekdays",
               source="chat", trust="owner")
    s.remember("fact", "dentist visit is at 4pm on friday",
               source="chat", trust="owner")
    assert s.db.execute("SELECT count(*) c FROM memory WHERE "
                        "superseded_by IS NULL").fetchone()["c"] == 2


def test_rupees_not_turned_into_dollars():
    assert _keep_owner_currency("crux budget is $1800", "crux budget 1800 rupees") \
        == "crux budget is 1800 rupees"
    assert _keep_owner_currency("costs $5", "it costs $5") == "costs $5"


def test_parallel_writers_make_one_row():
    import threading
    s = Store(tempfile.mkdtemp())
    out = []

    def w():
        out.append(s.remember("fact", "tablecraft launch is on the 18th",
                              source="chat", trust="owner"))
    ts = [threading.Thread(target=w) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert s.db.execute("SELECT count(*) c FROM memory WHERE "
                        "superseded_by IS NULL").fetchone()["c"] == 1


def test_bare_restatement_does_not_replace_dated_row():
    s = Store(tempfile.mkdtemp())
    a = s.remember("fact", "surat client owes 46k, due on the 20th",
                   source="chat", trust="owner")
    s.remember("fact", "surat client owes 46k", source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [a]


def test_dated_row_supersedes_earlier_bare_row():
    s = Store(tempfile.mkdtemp())
    s.remember("fact", "surat client owes 46k", source="chat", trust="owner")
    b = s.remember("fact", "surat client owes 46k, due on the 20th",
                   source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [b]


def test_c2_exact_dogfood_texts_correction_cue(tmp_path):
    """The model rewords the corrected fact and writes it via the remember
    tool (agent trust): his "no wait, 7pm not 6" still retires the stale
    row (dogfood C2 @400ac2d)."""
    import asyncio
    from stick.agent import _TURN_TEXT
    from tests.test_fixes import make_app, run
    app, srv = make_app(tmp_path, {"front": [], "memory": [],
                                   "supersede": [{"content": "NONE"}]})
    app.cfg.auto_memory = True
    old = app.store.remember("fact",
                             "mom's flight lands at 6pm on sunday, indigo",
                             source="chat", trust="owner")
    new = app.store.remember("fact", "mom's flight lands at 7 PM on Sunday.",
                             source="tool", trust="agent")

    async def go():
        _TURN_TEXT.set("no wait, 7pm not 6")
        await app._supersede_check("fact", "mom's flight lands at 7 PM on Sunday.", new)
    run(asyncio.wait_for(go(), timeout=20))
    row = app.store.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                               (old,)).fetchone()
    assert row["superseded_by"] == new
    srv.stop()


def test_preference_with_and_without_reason_is_one_row():
    s = Store(tempfile.mkdtemp())
    s.remember("preference", "never put calls before 11am",
               source="chat", trust="owner")
    b = s.remember("preference",
                   "never put calls before 11am, i am useless in the morning",
                   source="chat", trust="owner")
    s.remember("preference", "never put calls before 11am",
               source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [b]


def test_c2_correction_message_lands_the_new_value_row(tmp_path):
    """dogfood C2 on 3239c20, exact sequence: "mom's flight lands at 6pm
    on sunday, indigo" then "no wait, 7pm not 6". The correction message
    carries no fact words, so grounded extraction wrote nothing and both
    live rows kept saying 6pm. The corrected row must exist and the 6pm
    row must be superseded history."""
    import asyncio
    from tests.test_fixes import make_app, run
    app, srv = make_app(tmp_path, {
        "front": [{"content": "noted"}, {"content": "noted, 7pm"}],
        "memory": [{"content": "fact: mom's flight lands at 6pm on sunday, indigo"},
                   {"content": "NOTHING"}],
        "supersede": [{"content": "NONE"}] * 4})
    app.cfg.auto_memory = True

    async def go():
        await app.handle({"text": "mom's flight lands at 6pm on sunday, indigo",
                          "message_id": 1})
        for _ in range(200):
            if app.store.db.execute(
                    "SELECT COUNT(*) FROM memory").fetchone()[0]:
                break
            await asyncio.sleep(0.05)
        await app.handle({"text": "no wait, 7pm not 6", "message_id": 2})
        for _ in range(200):
            rows = app.store.db.execute(
                "SELECT text FROM memory WHERE superseded_by IS NULL"
            ).fetchall()
            if any("7pm" in r["text"].lower().replace(" ", "")
                   for r in rows):
                break
            await asyncio.sleep(0.05)
    run(asyncio.wait_for(go(), timeout=60))
    live = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()
    assert len(live) == 1, [r["text"] for r in live]
    assert "7pm" in live[0]["text"].lower().replace(" ", "")
    assert "6pm" not in live[0]["text"].lower().replace(" ", "")
    old = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NOT NULL"
    ).fetchall()
    assert any("6pm" in r["text"].replace(" ", "") for r in old), \
        [r["text"] for r in old]
    srv.stop()
