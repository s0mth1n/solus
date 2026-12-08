"""One fact, no duplicates; facts carry their source message; owner-explicit
saves of personal codes are stored; refusal is scoped to the secret part."""
import asyncio
from test_core import make_app, run
from solus.store import Store
from solus import tools


def test_reworded_duplicate_stores_once(tmp_path):
    st = Store(str(tmp_path))
    assert st.remember("fact", "his plate is MH12QZ4417", source="tool")
    assert st.remember("fact", "His plate is mh12qz4417", source="chat") is None
    assert st.remember("fact", "the gate code is 4417", source="tool")
    # a longer elaboration supersedes the short row, it is never dropped
    elab = st.remember("fact", "the gate code is 4417 for the main door",
                       source="chat")
    assert elab is not None
    # a genuinely different fact still lands
    assert st.remember("fact", "he prefers aisle seats on flights",
                       source="chat")
    live = st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()
    total = st.db.execute("SELECT text FROM memory").fetchall()
    assert len(live) == 3 and len(total) == 4


def test_tool_and_chat_paths_make_one_row(tmp_path):
    script = {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "his plate is MH12QZ4417"})]},
        {"content": "saved it"}],
        "memory": [
        {"content": "fact: his plate is MH12QZ4417"},   # auto-remember call
        {"content": "NOTHING"}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True

    async def go():
        await app.handle({"text": "remember my plate MH12QZ4417 please",
                          "message_id": 41})
        await asyncio.sleep(3.0)
    run(asyncio.wait_for(go(), timeout=30))
    rows = app.store.db.execute(
        "SELECT source, source_message_id FROM memory").fetchall()
    assert len(rows) == 1, [dict(r) for r in rows]
    assert rows[0]["source_message_id"] is not None
    srv.stop()


def test_owner_explicit_save_of_personal_code(tmp_path):
    st = Store(str(tmp_path))
    ctx = tools.ToolContext(None, st)
    ctx.is_worker = False

    class FakeApp:
        _current_msg_id = 41
    assert tools._remember({"kind": "fact", "text": "password is hunter2x"},
                           ctx, FakeApp()) == "refused: never store secrets in memory"
    # same call inside a chat turn where he said "save it"
    import sys
    from solus import agent as ag
    tok = ag._TURN_TEXT.set("the gate code is 4417, save it")
    try:
        out = tools._remember({"kind": "fact", "text": "password is hunter2x"},
                              ctx, FakeApp())
    finally:
        ag._TURN_TEXT.reset(tok)
    assert out == "saved"
    r = st.db.execute("SELECT status, source_message_id FROM memory").fetchone()
    assert r["status"] == "confirmed" and r["source_message_id"] == 41
    # a worker is refused even then
    ctx2 = tools.ToolContext(None, st)
    ctx2.is_worker = True
    tok = ag._TURN_TEXT.set("save it")
    try:
        assert tools._remember({"kind": "fact", "text": "password is hunter2x"},
                               ctx2, FakeApp()).startswith("refused")
    finally:
        ag._TURN_TEXT.reset(tok)


def test_auto_remember_scopes_secret_sentence(tmp_path):
    app, srv = make_app(tmp_path, {"memory": [
        {"content": "fact: his address is 12 MG Road Pune. wifi password is hunter22x"},
        {"content": "NOTHING"}]})
    app.cfg.auto_memory = True

    async def go():
        await app._auto_remember(
            "my address is 12 MG Road Pune and the wifi password is "
            "hunter22x, note both", 55)
    run(go())
    rows = app.store.db.execute(
        "SELECT text, source_message_id FROM memory").fetchall()
    assert len(rows) == 1
    assert "MG Road" in rows[0]["text"] and "hunter22" not in rows[0]["text"]
    assert rows[0]["source_message_id"] == 55
    srv.stop()


def test_cancellation_supersedes_shorter_fact(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "meeting with Sam at 5pm", source="chat")
    new_id = st.remember("fact", "meeting with Sam at 5pm was cancelled",
                         source="chat")
    assert new_id is not None
    rows = st.db.execute(
        "SELECT text, superseded_by FROM memory ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["superseded_by"] == new_id
    assert rows[1]["superseded_by"] is None
    # the live fact is the cancellation
    assert "cancelled" in st.recall("Sam")[0]


def test_elaboration_supersedes_but_restatement_collapses(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Sam lives in Pune", source="chat")
    assert st.remember("fact", "Sam lives in Pune near the college",
                       source="chat") is not None
    assert st.remember("fact", "sam lives in pune near the college",
                       source="tool") is None


def test_tentative_restatement_never_retires_owner_row(tmp_path):
    """The three probe shapes from dogfood pass 11: web, agent and
    whatsapp_import longer wordings land ALONGSIDE the owner's confirmed
    row, never supersede it."""
    st = Store(str(tmp_path))
    owner_rows = [
        st.remember("fact", "flight leaves at 7:40 pm",
                    source="chat", trust="owner"),
        st.remember("fact", "doctor appointment friday",
                    source="chat", trust="owner"),
        st.remember("fact", "gate code is 4417",
                    source="chat", trust="owner"),
    ]
    # web-sourced longer restatement
    st.remember("fact", "flight leaves at 7:40 pm tonight",
                source="tool", trust="web")
    # whatsapp-import longer restatement
    st.remember("fact", "doctor appointment friday 5pm",
                source="whatsapp_import")
    # agent-trust longer restatement
    st.remember("fact", "gate code is 4417 now",
                source="tool", trust="agent")
    live = st.db.execute(
        "SELECT id, text, trust, status FROM memory"
        " WHERE superseded_by IS NULL").fetchall()
    live_ids = {r["id"] for r in live}
    # every owner row still live
    assert all(i in live_ids for i in owner_rows)
    # the restatements landed too, as their own rows (outside sources
    # stay tentative; an agent-trust tool save is confirmed but still
    # never retires the owner's row)
    extra = [r for r in live if r["id"] not in owner_rows]
    assert len(extra) == 3
    assert sum(1 for r in extra if r["status"] == "tentative") == 2
    # owner facts still recallable
    assert any("7:40 pm" in r for r in st.recall("flight"))


def test_tentative_never_retires_confirmed_agent_row(tmp_path):
    st = Store(str(tmp_path))
    cid = st.remember("fact", "the build takes ten minutes",
                      source="tool", trust="agent")
    assert st.remember("fact", "the build takes ten minutes on ci",
                       source="web" , trust="web") is not None
    row = st.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                        (cid,)).fetchone()
    assert row["superseded_by"] is None     # confirmed row survived


def test_owner_correction_still_supersedes_owner_row(tmp_path):
    st = Store(str(tmp_path))
    old = st.remember("fact", "flight leaves at 7:40 pm",
                      source="chat", trust="owner")
    new = st.remember("fact", "flight leaves at 7:40 pm, moved to gate 9",
                      source="chat", trust="owner")
    assert new is not None
    row = st.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                        (old,)).fetchone()
    assert row["superseded_by"] == new      # owner correcting owner wins
