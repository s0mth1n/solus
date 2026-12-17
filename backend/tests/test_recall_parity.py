"""What he told me earlier, asked from where he is now.

Driven end to end, in the order he would ask: something said an hour ago,
something said a week ago, something said in a different chat, and
something never said at all. Then the two that matter most - a fact that
was corrected comes back as the new value, and a thing he never mentioned
comes back as "nothing remembered" rather than a plausible memory.

The store's answer surface (recall_answer) is what the reply reads from, so
these assertions are on the words he would see, not on row counts.
"""
import time

from solus import tools
from solus.store import Store
from test_core import make_app, run

HOUR = 3600
DAY = 86400


def _store():
    import tempfile
    return Store(tempfile.mkdtemp())


def _said(st, session, text, ago, role="user"):
    st.add_message(session, role, text)
    rid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.db.execute("UPDATE messages SET ts=? WHERE id=?",
                  (time.time() - ago, rid))
    st.db.commit()


def _app(tmp_path):
    return make_app(str(tmp_path), {"front": [{"content": "x"}],
                                    "worker": [{"content": "x"}]})


def _tool(app, name, args):
    ctx = tools.ToolContext(app.cfg, app.store)
    return run(tools.run_tool(name, args, ctx, app))


def test_something_said_an_hour_ago_is_found():
    st = _store()
    _said(st, "chat", "I am allergic to peanuts, keep them out", HOUR)
    hits = st.history_search("peanuts")
    assert hits and "allergic to peanuts" in hits[0], hits


def test_something_said_a_week_ago_is_found():
    st = _store()
    _said(st, "chat", "my bike service is on the 20th", 7 * DAY)
    hits = st.history_search("bike service")
    assert hits and "bike service is on the 20th" in hits[0], hits


def test_something_said_in_a_side_chat_is_not_the_main_chats_history():
    # docs/APP_INTERFACE.md, "Side chats": nothing said in a side chat enters
    # the main chat's context, summary, history search or /v1/history, and
    # recall is shared through long-term memory rather than by handing the
    # main chat another thread's raw text. 8df15053 asserted the opposite
    # here for a day; test_side_chats.py::test_side_thread_lifecycle_and_
    # isolation pins the same contract from the other side.
    st = _store()
    _said(st, "side:abc123", "the spare key is under the blue pot", 2 * HOUR)
    assert st.history_search("spare key") == []


def test_something_said_in_a_group_is_never_his_private_record():
    st = _store()
    _said(st, "group:12345", "my locker code in the group was 4412",
          2 * HOUR)
    assert st.history_search("locker code") == []


def test_the_recall_tool_does_not_reach_into_a_side_chat(tmp_path):
    # the same contract through the tool he actually gets, on the app's own
    # store, because a fix that only holds in the store is not the answer he
    # reads
    app, srv = _app(tmp_path)
    try:
        _said(app.store, "side:abc123",
              "the spare key is under the blue pot", 2 * HOUR)
        out = _tool(app, "recall", {"query": "spare key"})
        assert "blue pot" not in out, out
    finally:
        srv.stop()


def test_a_corrected_fact_comes_back_as_the_new_value():
    st = _store()
    now = time.time()
    old = st.remember("fact", "my flat is on the 3rd floor",
                      ts=now - 30 * DAY, chat_id="tg:1")
    new = st.remember("fact", "my flat is on the 5th floor",
                      ts=now - HOUR, chat_id="tg:1")
    st.supersede(old, new)
    answer = " ".join(st.recall_answer("which floor is my flat on"))
    assert "5th floor" in answer, answer
    assert "3rd floor" not in answer, answer


def test_a_thing_he_never_mentioned_says_so():
    st = _store()
    st.remember("fact", "my sister Meera lives in Pune",
                ts=time.time() - HOUR, chat_id="tg:1")
    answer = st.recall_answer("what is my passport number")
    assert answer == [Store.NOTHING], answer


def test_an_archived_group_row_is_never_his_private_record():
    # the archive was unfiltered, so a group thread filed there came back
    # through history_search as his private record (measured on main 12-17:
    # "my locker code archived was 9981" was returned). The live exclusion
    # was pinned; this one was not, and removing the archive filter left
    # every other test green.
    st = _store()
    st.db.execute(
        "INSERT INTO history_archive(session, role, content, ts) "
        "VALUES (?,?,?,?)",
        ("group:12345", "user", "my locker code archived was 9981",
         time.time() - HOUR))
    st.db.commit()
    assert st.history_search("locker code") == []


def test_an_archived_chat_row_is_still_found():
    # the exclusion is a group's thread, not the archive: a batch he filed
    # under his own chat is still his record
    st = _store()
    st.db.execute(
        "INSERT INTO history_archive(session, role, content, ts) "
        "VALUES (?,?,?,?)",
        ("chat-lease", "user", "the lease renewal is signed",
         time.time() - HOUR))
    st.db.commit()
    hits = st.history_search("lease renewal")
    assert hits and "lease renewal is signed" in hits[0], hits


def test_the_tool_description_promises_what_it_does():
    # _DESCS overwrites the FRONT_TOOLS wording at import, so the map is
    # what the model actually reads: asserting the spec's own text would
    # have passed while the model was still told "in this chat"
    spec = [t for t in tools.FRONT_TOOLS
            if t["function"]["name"] == "history_search"][0]
    d = spec["function"]["description"].lower()
    assert "side chat" in d, d
    assert "archive" in d, d
    assert "group" in d, d
