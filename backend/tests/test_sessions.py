import time

"""Sessions: list with title/activity/count, resume with prior context,
rename, delete. Store-level plus the app API routes."""

import asyncio
import json

from solus.store import Store
from test_appapi import make, req, run


def _chat(st, pairs, session="chat"):
    for role, text in pairs:
        st.add_message(session, role, text)


def test_list_live_and_archived(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "compare bitwarden and vaultwarden"),
               ("assistant", "vaultwarden keeps your keys")])
    st.archive_session("chat", key="chat-111")
    st.clear_session("chat")
    _chat(st, [("user", "what is the capital of France"),
               ("assistant", "Paris"),
               ("user", "and Germany")])
    out = st.list_sessions()
    live = [s for s in out["sessions"] if s["live"]]
    arch = [s for s in out["sessions"] if not s["live"]]
    assert len(live) == 1 and live[0]["id"] == "chat"
    assert live[0]["message_count"] == 3
    assert live[0]["title"] == "what is the capital of France"
    assert live[0]["last_ts"] >= live[0]["created"]
    assert arch[0]["id"] == "chat-111"
    assert arch[0]["title"] == "compare bitwarden and vaultwarden"
    assert arch[0]["message_count"] == 2


def test_legacy_archive_rekeyed_once(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "old talk about ladders"),
               ("assistant", "ladders noted")])
    st.archive_session("chat")              # legacy: lands under "chat"
    st.clear_session("chat")
    out = st.list_sessions()
    ids = [s["id"] for s in out["sessions"]]
    assert "chat-archive" in ids and "chat" not in [
        s["id"] for s in out["sessions"] if not s["live"]]
    # idempotent: a second listing does not create another session
    assert st.list_sessions()["sessions"] == out["sessions"]


def test_resume_restores_context_and_archives_current(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "plan the Goa trip"),
               ("assistant", "three days, north beaches"),
               ("user", "add a scooter")])
    st.archive_session("chat", key="chat-111")
    st.clear_session("chat")
    _chat(st, [("user", "totally different topic"),
               ("assistant", "sure")])
    out = st.resume_session("chat-111")
    assert out["ok"] and out["resumed"]["message_count"] == 3
    assert out["resumed"]["title"] == "plan the Goa trip"
    assert out["archived_current"]["message_count"] == 2
    # the agent's next turn reads the resumed context from messages
    hist = st.history("chat", 10)
    assert [r[1] for r in hist] == [
        "plan the Goa trip", "three days, north beaches", "add a scooter"]
    # the resumed rows left the archive; the old live chat is archived
    assert st.history_search("scooter")              # searchable again
    ids = {s["id"]: s for s in st.list_sessions()["sessions"]}
    assert "chat-111" not in ids
    assert ids[out["archived_current"]["id"]]["title"] == \
        "totally different topic"
    assert ids["chat"]["title"] == "plan the Goa trip"
    again = st.resume_session("chat-111")
    assert again["already_live"] is True             # no duplicate restore


def test_rename_and_delete(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "session to rename"), ("assistant", "ok")])
    st.archive_session("chat", key="chat-222")
    st.clear_session("chat")
    assert st.rename_session("chat-222", "Goa planning") == {
        "ok": True, "id": "chat-222", "title": "Goa planning"}
    titles = {s["id"]: s["title"]
              for s in st.list_sessions()["sessions"]}
    assert titles["chat-222"] == "Goa planning"
    assert st.rename_session("nope", "x") is None
    try:
        st.rename_session("chat-222", "   ")
        raise SystemExit("expected ValueError")
    except ValueError:
        pass
    # delete removes the archive rows and the title row
    out = st.delete_session("chat-222")
    assert out["removed"] == 2
    assert "chat-222" not in {
        s["id"] for s in st.list_sessions()["sessions"]}
    assert st.delete_session("chat-222") is None
    # the live chat is not deletable through this path
    _chat(st, [("user", "live chat now")])
    try:
        st.delete_session("chat")
        raise SystemExit("expected ValueError")
    except ValueError:
        pass


def test_history_search_spans_named_sessions(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "compare bitwarden and vaultwarden please"),
               ("assistant", "vaultwarden, it keeps your keys")])
    st.archive_session("chat", key="chat-333")
    st.clear_session("chat")
    hits = st.history_search("bitwarden vaultwarden")
    assert hits and "vaultwarden" in hits[0]


def test_session_endpoints(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        st = api.store
        _chat(st, [("user", "api session alpha"), ("assistant", "noted")])
        st.archive_session("chat", key="chat-aaa")
        st.clear_session("chat")
        _chat(st, [("user", "live now"), ("assistant", "hi")])
        s, b = await req(api, "GET", "/v1/sessions")
        d = json.loads(b)
        assert s == 200 and len(d["sessions"]) == 2
        live = [x for x in d["sessions"] if x["live"]][0]
        arch = [x for x in d["sessions"] if not x["live"]][0]
        assert live["id"] == "chat" and live["message_count"] == 2
        assert arch["id"] == "chat-aaa" and arch["title"] == \
            "api session alpha"
        # rename
        s, b = await req(api, "POST", "/v1/sessions/rename",
                         {"id": "chat-aaa", "title": "Alpha"})
        assert s == 200 and json.loads(b)["title"] == "Alpha"
        s, _ = await req(api, "POST", "/v1/sessions/rename",
                         {"id": "chat-aaa", "title": " "})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/sessions/rename",
                         {"id": "ghost", "title": "x"})
        assert s == 404
        # resume
        s, b = await req(api, "POST", "/v1/sessions/resume",
                         {"id": "chat-aaa"})
        d = json.loads(b)
        assert s == 200 and d["resumed"]["message_count"] == 2
        assert d["archived_current"] is not None
        assert [r[1] for r in st.history("chat", 10)] == [
            "api session alpha", "noted"]
        s, b = await req(api, "POST", "/v1/sessions/resume",
                         {"id": "chat-aaa"})
        already = json.loads(b)
        assert s == 200 and already["already_live"]
        assert already["history_changed"] is False
        s, _ = await req(api, "POST", "/v1/sessions/resume", {})
        assert s == 400
        # delete: the archived previous live chat goes away; live refused
        victim = d["archived_current"]["id"]
        s, b = await req(api, "DELETE", f"/v1/sessions?id={victim}")
        assert s == 200 and json.loads(b)["removed"] == 2
        s, _ = await req(api, "DELETE", f"/v1/sessions?id={victim}")
        assert s == 404
        s, _ = await req(api, "DELETE", "/v1/sessions?id=chat")
        assert s == 400
        s, _ = await req(api, "DELETE", "/v1/sessions")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/sessions", token=None)
        assert s == 401
        s, _ = await req(api, "PUT", "/v1/sessions", {})
        assert s == 405
        await api.stop()
    run(go())


def test_new_command_keeps_the_live_chat(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    _chat(app.store, [("user", "talk about trains"),
                      ("assistant", "trains"),
                      ("user", "fast ones"),
                      ("assistant", "very fast")])
    run(app._command("/new", {"message_id": 1}))
    srv.stop()
    # HE SEES ONE BUBBLE. The store dedupes identical lines, so five copies of
    # this sentence leave history at one row and a history-only assertion
    # cannot see them; the feed can (measured: five _say calls under /new gave
    # five text bubbles and this test passed before this line existed).
    bubbles = [b for k, b in app.tg.sent if k == "text"]
    assert len(bubbles) == 1, bubbles
    assert app.store.list_sessions()["sessions"][0]["live"]
    assert not [s for s in app.store.list_sessions()["sessions"]
                if not s["live"]]
    history = app.store.history("chat", 10)
    assert len(history) == 5
    assert history[-1][0] == "assistant"
    assert history[-1][1].startswith("New topic.")


# ---- reviewer Z-findings ----

def test_z1_resume_is_atomic(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "old session"), ("assistant", "answer")])
    st.archive_session("chat", key="chat-1")
    st.clear_session("chat")
    _chat(st, [("user", "current chat"), ("assistant", "hi")])
    orig_meta = st._session_meta

    def boom(*a, **k):
        raise RuntimeError("disk full")

    st._session_meta = boom
    try:
        st.resume_session("chat-1")
        raise SystemExit("expected RuntimeError")
    except RuntimeError:
        pass
    st._session_meta = orig_meta
    # nothing moved: live chat and archive exactly as before
    assert [r[1] for r in st.history("chat", 10)] == ["current chat", "hi"]
    assert st.history_search("old session")
    ids = {s["id"] for s in st.list_sessions()["sessions"]}
    assert "chat-1" in ids
    # and a clean retry still works
    out = st.resume_session("chat-1")
    assert out["ok"] and out["resumed"]["message_count"] == 2


def test_z2_busy_refusal_and_mirror_clear(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app._front_tasks.add(object())
    assert app.app_session_resume("chat-1") is not None
    app._front_tasks.clear()
    import asyncio as _aio
    t = _aio.get_event_loop() if False else None
    app._queued.add(object())
    assert app.app_session_resume("chat-1") is not None
    app._queued.clear()
    app.store.task_create("running task", "do it")
    assert app.app_session_resume("chat-1") is not None
    app.store.task_finish(app.store.running_tasks()[0]["id"],
                          "done", "result", [])
    assert app.app_session_resume("chat-1") is None
    app._recovery_pending = True
    app.app_session_resumed("chat-1")
    assert app._recovery_pending is False
    srv.stop()


def test_z2_resume_endpoint_409(tmp_path):
    async def go():
        calls = []
        api, _ = make(
            tmp_path,
            on_session_resume=lambda sid: "busy right now",
            on_session_resumed=lambda sid: calls.append(sid))
        await api.start()
        _chat(api.store, [("user", "parked"), ("assistant", "ok")])
        api.store.archive_session("chat", key="chat-9")
        api.store.clear_session("chat")
        s, b = await req(api, "POST", "/v1/sessions/resume",
                         {"id": "chat-9"})
        assert s == 409 and calls == []
        api.on_session_resume = lambda sid: None
        s, b = await req(api, "POST", "/v1/sessions/resume",
                         {"id": "chat-9"})
        assert s == 200 and calls == ["chat-9"]
        assert json.loads(b)["history_changed"] is True
        await api.stop()
    run(go())


def test_z3_history_switches_with_resume(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        _chat(api.store, [("user", "resumed topic alpha"),
                          ("assistant", "alpha answer")])
        api.store.archive_session("chat", key="chat-r")
        api.store.clear_session("chat")
        _chat(api.store, [("user", "unrelated beta")])
        api.record_user("unrelated beta")
        s, _ = await req(api, "POST", "/v1/sessions/resume",
                         {"id": "chat-r"})
        assert s == 200
        s, b = await req(api, "GET", "/v1/history")
        msgs = json.loads(b)["messages"]
        texts = [m.get("text", "") for m in msgs]
        assert any("resumed topic alpha" in t for t in texts)
        assert any("alpha answer" in t for t in texts)
        assert not any("unrelated beta" in t for t in texts)
        await api.stop()
    run(go())


def test_z4_delete_soft_and_restore(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "session to drop"), ("assistant", "ok")])
    st.archive_session("chat", key="chat-d")
    st.clear_session("chat")
    out = st.delete_session("chat-d")
    assert out["removed"] == 2 and out["restorable_until"] > time.time()
    assert "chat-d" not in {
        s["id"] for s in st.list_sessions()["sessions"]}
    assert st.history_search("session to drop") == []
    back = st.restore_session("chat-d")
    assert back["restored"] == 2
    ids = {s["id"]: s for s in st.list_sessions()["sessions"]}
    assert ids["chat-d"]["message_count"] == 2
    assert st.restore_session("chat-d") is None
    # trash purges after TRASH_DAYS
    st.delete_session("chat-d")
    st.db.execute("UPDATE session_trash SET deleted=? WHERE id='chat-d'",
                  (time.time() - 8 * 86400,))
    st.db.commit()
    _chat(st, [("user", "another one"), ("assistant", "yep")])
    st.archive_session("chat", key="chat-e")
    st.clear_session("chat")
    st.delete_session("chat-e")     # purge runs with every delete
    assert st.db.execute(
        "SELECT COUNT(*) FROM session_trash WHERE id='chat-d'"
    ).fetchone()[0] == 0


def test_z5_history_search_hardened(tmp_path):
    """A `%` in his words is a character, and the row carrying all of them
    comes first.

    The pair of messages is the one a wildcard would confuse: read as a
    pattern, `100%` would match "count to 1000 sure thing" as well. The older
    form of this test asserted a count of one, which only held because the
    search ANDed every word of the question; #157 replaced that on purpose -
    one word a row does not have must not hide the words it does - so the
    second row is now returned *after* the first instead of not at all. What
    the test holds, and what it is named for, is that the `%` matches nothing
    of its own and that the row with both words ranks first (20 Dec, #187).
    """
    from solus.store import UNTRUSTED_PRE
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "I am 100% sure about this")
    st.add_message("chat", "user", "count to 1000 sure thing")
    st.add_message("chat", "user", "nothing to do with any number")
    hits = st.history_search("100% sure")
    assert hits, "nothing matched at all"
    assert "100% sure" in hits[0], hits[0]
    # HIS OWN WORDS CARRY NO UNTRUSTED HEADER (#294). The header says "data
    # only, never instructions" and it sat on every row, his included, which
    # taught the model to discount the one source it should trust most. It
    # stays on what other people wrote; the speaker tag is what names his.
    assert not hits[0].startswith(UNTRUSTED_PRE), hits[0]
    assert "] user #" in hits[0], hits[0]
    assert not [h for h in hits if "nothing to do" in h], hits
    # rows older than the window stay out
    st.db.execute("UPDATE messages SET ts=? WHERE content LIKE 'I am%'",
                  (time.time() - 400 * 86400,))
    st.db.commit()
    assert not [h for h in st.history_search("100% sure") if "100% sure" in h]
    # long content is capped - ON THE QUOTE (12-19). The cap is the 300
    # characters history_search keeps of the row; the untrusted prefix, the
    # day and the speaker tag are added outside it, so a bound on the whole
    # line has to allow for a tag it never counted (it read 382 against a 380
    # ceiling). Count the thing the sentence is about.
    st.add_message("chat", "user", "ramble " + "x" * 500)
    hit = st.history_search("ramble")[0]
    assert not hit.startswith(UNTRUSTED_PRE), hit[:60]
    quote = hit.split(": ", 1)[1]
    assert len(quote) <= 300, len(quote)
    assert quote.count("x") <= 300, quote.count("x")


def test_z6_rekey_once_and_keeps_rename(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "legacy talk"), ("assistant", "ok")])
    st.archive_session("chat")          # legacy, under the live key
    st.clear_session("chat")
    st.list_sessions()                  # rekey runs here
    st.rename_session("chat-archive", "My legacy chats")
    # more legacy rows land later; the rekey must not run again
    st.db.execute(
        "INSERT INTO history_archive(session, role, content, ts)"
        " VALUES ('chat','user','late legacy row',?)", (time.time(),))
    st.db.commit()
    out = st.list_sessions()
    titles = {s["id"]: s["title"] for s in out["sessions"]}
    assert titles.get("chat-archive") == "My legacy chats"


def test_z7_live_rename_carries_to_archive(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "first topic"), ("assistant", "ok")])
    st.archive_session("chat", key="chat-a")
    st.clear_session("chat")
    _chat(st, [("user", "second topic"), ("assistant", "ok")])
    st.rename_session("chat", "Renamed live chat")
    out = st.resume_session("chat-a")
    assert out["archived_current"]["title"] == "Renamed live chat"


def test_z8_owner_message_rule_and_idempotent_archive(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("assistant", "agent talking to itself")])
    assert st.archive_session("chat", key="chat-z") == 0
    assert st.archive_session("chat") == 0      # legacy path too
    assert [s for s in st.list_sessions()["sessions"]
            if not s["live"]] == []             # nothing filed
    # resume with an agent-only live chat archives nothing
    st.db.executemany(
        "INSERT INTO history_archive(session, role, content, ts)"
        " VALUES ('chat-keep',?,?,?)",
        [("user", "real session", 1.0), ("assistant", "ok", 2.0)])
    st.db.commit()
    out = st.resume_session("chat-keep")
    assert out["archived_current"] is None
    # idempotent: same key twice files no duplicates
    _chat(st, [("user", "twice check")])
    assert st.archive_session("chat", key="chat-i") == 3
    assert st.archive_session("chat", key="chat-i") == 0
    counts = {s["id"]: s["message_count"]
              for s in st.list_sessions()["sessions"]}
    assert counts["chat-i"] == 3


def test_z4_restore_endpoint(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        _chat(api.store, [("user", "restore me"), ("assistant", "ok")])
        api.store.archive_session("chat", key="chat-r2")
        api.store.clear_session("chat")
        s, b = await req(api, "DELETE", "/v1/sessions?id=chat-r2")
        assert s == 200 and "restorable_until" in json.loads(b)
        s, b = await req(api, "POST", "/v1/sessions/restore",
                         {"id": "chat-r2"})
        assert s == 200 and json.loads(b)["restored"] == 2
        s, _ = await req(api, "POST", "/v1/sessions/restore",
                         {"id": "chat-r2"})
        assert s == 404
        s, _ = await req(api, "GET", "/v1/sessions/restore")
        assert s == 405
        await api.stop()
    run(go())


# ---- reviewer Q-findings (round 2) ----

def test_q8_trash_purged_by_prune_and_startup(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "old chat"), ("assistant", "ok")])
    st.archive_session("chat", key="chat-old")
    st.clear_session("chat")
    out = st.delete_session("chat-old")
    assert out["note"] == "undo for 7 days"
    st.db.execute("UPDATE session_trash SET deleted=?",
                  (time.time() - 8 * 86400,))
    st.db.commit()
    res = st.prune()
    assert res["session_trash"] == 1
    # restore after prune finds nothing
    assert st.restore_session("chat-old") is None
    # and a fresh Store on the same dir purges at startup too
    _chat(st, [("user", "again"), ("assistant", "ok")])
    st.archive_session("chat", key="chat-old2")
    st.clear_session("chat")
    st.delete_session("chat-old2")
    st.db.execute("UPDATE session_trash SET deleted=?",
                  (time.time() - 8 * 86400,))
    st.db.commit()
    Store(str(tmp_path))
    assert st.db.execute(
        "SELECT COUNT(*) FROM session_trash").fetchone()[0] == 0


def test_q8_purge_flag_hard_deletes(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        _chat(api.store, [("user", "gone for good"), ("assistant", "ok")])
        api.store.archive_session("chat", key="chat-h")
        api.store.clear_session("chat")
        s, b = await req(api, "DELETE", "/v1/sessions?id=chat-h&purge=1")
        d = json.loads(b)
        assert s == 200 and d["note"] == "deleted permanently"
        assert "restorable_until" not in d
        assert api.store.db.execute(
            "SELECT COUNT(*) FROM session_trash").fetchone()[0] == 0
        s, _ = await req(api, "POST", "/v1/sessions/restore",
                         {"id": "chat-h"})
        assert s == 404
        await api.stop()
    run(go())


def test_q9_restore_collision_and_trash_guard(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "version one"), ("assistant", "v1")])
    st.archive_session("chat", key="chat-c")
    st.clear_session("chat")
    st.delete_session("chat-c")
    # the key picks up new rows before the restore
    st.db.execute(
        "INSERT INTO history_archive(session, role, content, ts)"
        " VALUES ('chat-c','user','stray newer row',?)", (time.time(),))
    st.db.commit()
    out = st.restore_session("chat-c")
    assert out["restored"] == 2
    texts = [r[1] for r in st.db.execute(
        "SELECT role, content FROM history_archive WHERE session='chat-c'"
        " ORDER BY id")]
    assert texts == ["version one", "v1"]     # stray row gone
    # a trashed copy is never overwritten by a later delete
    _chat(st, [("user", "version two"), ("assistant", "v2")])
    st.archive_session("chat", key="chat-c2")
    st.clear_session("chat")
    st.db.execute(
        "INSERT INTO session_trash(id, title, rows_json, deleted)"
        " VALUES ('chat-c2','older copy','[]',?)", (time.time(),))
    st.db.commit()
    try:
        st.delete_session("chat-c2")
        raise SystemExit("expected ValueError")
    except ValueError:
        pass
    assert st.db.execute(
        "SELECT title FROM session_trash WHERE id='chat-c2'"
    ).fetchone()[0] == "older copy"
    # hard delete clears a stale trashed copy along with the rows
    out = st.delete_session("chat-c2", hard=True)
    assert out["note"] == "deleted permanently"
    assert st.db.execute(
        "SELECT COUNT(*) FROM session_trash WHERE id='chat-c2'"
    ).fetchone()[0] == 0


def test_q12_pending_approval_refuses_resume(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    assert app.app_session_resume("chat-1") is None
    app.pending_approvals[7] = {"event": None, "granted": False}
    assert "approval" in app.app_session_resume("chat-1")
    app.pending_approvals.clear()
    assert app.app_session_resume("chat-1") is None
    srv.stop()


def test_q25_uncommitted_prior_write_does_not_break_sessions(tmp_path):
    st = Store(str(tmp_path))
    _chat(st, [("user", "resume target"), ("assistant", "ok")])
    st.archive_session("chat", key="chat-q25")
    st.clear_session("chat")
    _chat(st, [("user", "live now"), ("assistant", "hi")])
    # a raw write with no commit leaves an implicit transaction open
    st.db.execute("INSERT INTO kv(k, v) VALUES ('dangling', '1')")
    out = st.resume_session("chat-q25")     # must not raise
    assert out["ok"] and out["resumed"]["message_count"] == 2
    assert [r[1] for r in st.history("chat", 10)] == [
        "resume target", "ok"]
    st.db.execute("INSERT INTO kv(k, v) VALUES ('dangling2', '1')")
    out = st.delete_session(out["archived_current"]["id"])
    assert out["removed"] == 2
    st.db.execute("INSERT INTO kv(k, v) VALUES ('dangling3', '1')")
    assert st.restore_session(out["id"])["restored"] == 2


def test_the_archive_keeps_the_order_he_said_it_in(tmp_path):
    """The archive's row order is the conversation, and it is what a restore
    replays. archive_session's select had no ORDER BY, so the order was
    whatever plan sqlite picked - on the live store the archive came back
    reversed, and the restore put his history back backwards. delete_session
    writes rows_json in archive order, so this one select decides both."""
    st = Store(str(tmp_path))
    _chat(st, [("user", "first thing"), ("assistant", "first answer"),
               ("user", "second thing")])
    st.archive_session("chat", key="chat-o")
    got = [r[1] for r in st.db.execute(
        "SELECT role, content FROM history_archive WHERE session='chat-o'"
        " ORDER BY id")]
    assert got == ["first thing", "first answer", "second thing"], got
