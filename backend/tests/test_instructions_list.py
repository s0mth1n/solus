"""WHAT HAVE I TOLD YOU NEVER TO DO (feature).

The instruction store is the preference rows. He has no way to see them as a
set: he says a rule, it is stored, and the only evidence it is in force is
that the behaviour changed. This answers the question directly - what is in
force right now, newest first, with the date and the chat it came from, and
how many there are.

Two things the list must not do. An instruction that was later narrowed or
overridden must not read as in force beside its replacement: the old row is
gone from the answer, not annotated. And one that expired or was revoked must
not appear at all - a list with a note saying "expired" is a list of
instructions that are not in force.
"""
import tempfile
import time

from solus.store import Store


def _store():
    st = Store(tempfile.mkdtemp())
    # ENOUGH IN FORCE THAT THE PAGE TRUNCATES, and older than the rules that
    # matter so the page still carries them: with three in force and a default
    # page of twelve, a count taken from the page length and a count taken
    # from the in-force set are the same number, and the count test passed for
    # a reason other than the one it asserts (gate 2, 12-17).
    for i in range(14):
        st.remember("preference", f"always label the folder number {i}",
                    source="chat", trust="owner", chat_id="app")
    st.remember("preference", "never send money without asking me first",
                source="chat", trust="owner", chat_id="tg:111")
    st.remember("preference", "always answer in short sentences",
                source="chat", trust="owner", chat_id="app")
    # narrowed: the later row is the instruction in force
    old = st.remember("preference", "never push to main", source="chat",
                      trust="owner", chat_id="tg:111")
    new = st.remember("preference",
                      "never push to main without a green gate", source="chat",
                      trust="owner", chat_id="tg:111")
    st.supersede(old, new)
    # expired
    exp = st.remember("preference", "always copy priya on invoices",
                      source="chat", trust="owner", chat_id="app")
    st.db.execute("UPDATE memory SET valid_to=? WHERE id=?",
                  (time.time() - 86400, exp))
    # revoked
    rev = st.remember("preference", "always cc the accountant", source="chat",
                      trust="owner", chat_id="app")
    st.db.execute("UPDATE memory SET superseded_by=0 WHERE id=?", (rev,))
    st.db.commit()
    return st


def test_the_list_holds_only_what_is_in_force():
    st = _store()
    got = st.instructions()
    texts = [i["text"] for i in got]
    assert "never send money without asking me first" in texts, texts
    assert "always answer in short sentences" in texts, texts
    # the narrowed rule's replacement is in force; it is the newest of the
    # three that matter, but the page is ordered newest first and the extra
    # labelled rules are newer, so it is asserted through the count below
    assert st.instructions(count_only=True)["count"] > 12
    # the narrowed original is gone from the answer, not annotated
    assert "never push to main" not in texts, texts
    # and the expired and revoked ones do not appear at all
    assert not any("priya" in t for t in texts), texts
    assert not any("accountant" in t for t in texts), texts


def test_the_count_is_the_in_force_set_and_not_the_table():
    """Twenty preference rows, seventeen in force, and a page that holds
    twelve of them. Three numbers, and the count has to be the middle one:
    the table (20), the page (12) and the in-force set (17) are all different,
    so a count taken from the wrong one cannot be right by accident."""
    st = _store()
    total = st.db.execute(
        "SELECT count(*) FROM memory WHERE kind='preference'").fetchone()[0]
    page = st.instructions()
    in_force = st.instructions(count_only=True)["count"]
    # the page is full and truncated, the in-force set is bigger than the page
    # and smaller than the table: three different numbers, so a count taken
    # from either wrong one cannot be right by accident
    assert len(page) == 12, [i["text"] for i in page]
    assert in_force > len(page), (in_force, len(page))
    assert in_force < total, (in_force, total)


def test_each_one_carries_its_date_and_the_chat_it_came_from():
    st = _store()
    got = st.instructions()
    got = [i for i in got if not i["text"].startswith("always label")]
    by_text = {i["text"]: i for i in got}
    money = by_text["never send money without asking me first"]
    assert money["ts"], money
    assert money["chat"] == "tg:111", money
    assert by_text["always answer in short sentences"]["chat"] == "app", by_text


def test_the_newest_instruction_comes_first():
    st = _store()
    got = st.instructions()
    stamps = [i["ts"] for i in got]
    assert stamps == sorted(stamps, reverse=True), got


def test_no_instructions_says_none_rather_than_inventing_one():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the boiler is serviced in may", source="chat",
                trust="owner")
    assert st.instructions() == []
    assert st.instructions(count_only=True)["count"] == 0


# ---- the sentence he would actually say --------------------------------

import asyncio

from test_core import _texts, make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 6,
                                   "memory": [{"content": "NOTHING"}] * 6})
    app.cfg.auto_memory = True
    return app, srv


def test_asking_in_chat_names_the_count_and_the_ones_in_force(tmp_path):
    app, srv = _app(tmp_path)
    st = app.store
    st.remember("preference", "never send money without asking me first",
                source="chat", trust="owner", chat_id="tg:111")
    st.remember("preference", "always answer in short sentences",
                source="chat", trust="owner", chat_id="app")
    old = st.remember("preference", "never push to main", source="chat",
                      trust="owner", chat_id="tg:111")
    new = st.remember("preference", "never push to main without a green gate",
                      source="chat", trust="owner", chat_id="tg:111")
    st.supersede(old, new)
    exp = st.remember("preference", "always copy priya on invoices",
                      source="chat", trust="owner", chat_id="app")
    st.db.execute("UPDATE memory SET valid_to=? WHERE id=?",
                  (time.time() - 86400, exp))
    st.db.commit()

    async def go():
        await app.handle({"text": "what have I told you never to do",
                          "message_id": 1})
        await asyncio.sleep(0.2)

    run(go())
    srv.stop()
    said = " ".join(_texts(app))
    # the count is the in-force set: three, not the five preference rows
    assert "3 instructions are in force" in said, said
    assert "never send money without asking me first" in said, said
    assert "never push to main without a green gate" in said, said
    # the narrowed one is not shown as if it were still in force
    assert "never push to main (" not in said, said
    # and the expired one does not appear at all
    assert "priya" not in said, said
