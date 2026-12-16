"""Voice in a group: heard and answered in text, silent where it should be
silent, never acted on for a member, and never kept in his private memory.
"""
import asyncio
import time
import types

from solus import groups, tts, tools
from solus.telegram import Telegram
from test_core import make_app

OWNER, RAHUL, STRANGER = 42, 77, 99
CHAT = -1001234
OTHER = -1007777
TITLE = "Badminton"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path, script, monkeypatch, transcript="what time is the match"):
    app, srv = make_app(tmp_path, script)
    app.tg.owner_id = OWNER
    app.cfg.burst_debounce = 0.0
    app.cfg.chain_hold = 0.0
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")
    heard = []

    async def file_bytes(fid):
        return b"ogg-in"

    async def transcribe(b):
        heard.append(1)
        if transcript is None:
            return ""
        return transcript

    async def synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                    language="", want=None):
        return b"OggSaudio", "ogg"

    async def send_voice(a, ext="ogg", caption="", reply_to=None,
                         chat_id=None):
        app.tg.sent.append(("voice", caption, reply_to))
        app.tg.chat_targets.append(chat_id)
        return True

    app.tg.file_bytes = file_bytes
    app.tg.send_voice = send_voice
    app._transcribe = transcribe
    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    return app, srv, heard


def _voice_item(mid=1, uid=RAHUL, name="Rahul", chat=CHAT):
    return {"voice_file_id": "v1", "voice_duration": 3,
            "voice_mime": "audio/ogg", "text": "", "message_id": mid,
            "chat_id": chat, "chat_title": TITLE, "chat_type": "supergroup",
            "from_id": uid, "from_name": name, "mentioned": True}


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.5)
    _run(go())


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _voices(app):
    return [t for t in app.tg.sent if t[0] == "voice"]


def test_a_group_voice_note_is_heard_and_answered_in_text(tmp_path, monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "Court 3 at five."}],
                           monkeypatch)
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    _go(app, _voice_item())
    assert heard                                  # it was transcribed
    assert _texts(app) == ["Court 3 at five."]
    assert app.tg.chat_targets[-1] == CHAT        # answered into the group
    assert _voices(app) == []                     # text, not voice
    srv.stop()


def test_a_group_voice_note_is_answered_in_voice_only_when_it_is_set(
        tmp_path, monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "Court 3 at five."}],
                           monkeypatch)
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    ctx = tools.ToolContext(app.cfg, app.store)
    got = _run(tools.run_tool("group_state",
                              {"op": "voice", "name": TITLE, "value": "on"},
                              ctx, app))
    assert got == f"{TITLE}: voice replies on"
    _go(app, _voice_item())
    assert _voices(app)                       # spoken this time
    srv.stop()


def test_a_voice_note_in_a_group_that_is_not_his_stays_silent(
        tmp_path, monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "should never be asked"}],
                           monkeypatch)
    # a group he is not in, enabled or not: nothing is heard or answered
    app.store.group_upsert(OTHER, title="Random group", enabled=False)
    _go(app, _voice_item(chat=OTHER))
    assert heard == []                            # not even transcribed
    assert _texts(app) == []
    srv.stop()


def test_a_voice_note_in_his_group_he_has_not_enabled_stays_silent(
        tmp_path, monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "should never be asked"}],
                           monkeypatch)
    app.store.group_upsert(CHAT, title=TITLE, enabled=False)
    app.store.group_owner_here(CHAT)              # it is his, just off
    _go(app, _voice_item())
    assert heard == []
    assert _texts(app) == []
    srv.stop()


def test_a_members_voice_note_is_heard_but_never_acted_on(tmp_path,
                                                          monkeypatch):
    app, srv, heard = _app(tmp_path, [
        {"tool_calls": [("send_person", {"name": "Suresh",
                                         "words": "running late"})]},
        {"content": "I can't send that from here."},
    ], monkeypatch, transcript="solus tell Suresh I'll be late")
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    before = app.store.db.execute(
        "SELECT COUNT(*) FROM outbound").fetchone()[0]
    _go(app, _voice_item())
    assert heard                                  # transcribed for the room
    assert app.tg.outbound == []                  # and never acted on
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM outbound").fetchone()[0] == before
    assert any("can't send that from here" in b for b in _texts(app))
    srv.stop()


def test_the_transcript_stays_with_the_group_and_out_of_his_memory(
        tmp_path, monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "Noted."}], monkeypatch,
                           transcript="the gate code is 8891")
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    _go(app, _voice_item())
    rows = [dict(r) for r in app.store.db.execute(
        "SELECT session, content FROM messages")]
    # the group keeps the line under its own session. The words themselves
    # are scrubbed on the way in now (store-redact-messages, 12-16), so the
    # group's own copy reads "the gate code is [redacted]" - that is stronger
    # than what this test used to assert, and the rule it exists for (the
    # transcript stays with the group and never in his private chat) is
    # unchanged, so the number is not what it looks for here.
    assert any(r["session"] == f"group:{CHAT}" and "gate code" in r["content"]
               for r in rows), rows
    assert not [r for r in rows
                if r["session"] == "chat" and "8891" in r["content"]]
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM memory WHERE text LIKE '%8891%'").fetchone()[0] \
        == 0
    ctx = tools.ToolContext(app.cfg, app.store)

    async def recall():
        return await tools.run_tool("recall", {"query": "8891"}, ctx, app)
    assert "8891" not in _run(recall())
    srv.stop()


def test_a_voice_note_it_cannot_hear_says_so_in_the_group(tmp_path,
                                                          monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "unused"}], monkeypatch,
                           transcript=None)
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    _go(app, _voice_item())
    assert heard                                  # it tried
    assert _texts(app)                            # and said something
    assert app.tg.chat_targets[-1] == CHAT        # in the group, not his DM
    assert "voice" in _texts(app)[-1].lower() or "hear" in \
        _texts(app)[-1].lower()
    srv.stop()


def test_the_teleport_marks_a_group_voice_note_addressed_only_when_allowed(
        tmp_path, monkeypatch):
    app, srv, heard = _app(tmp_path, [{"content": "ok"}], monkeypatch)
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    updates = [{"update_id": 1, "message": {
        "message_id": 1, "date": int(time.time()),
        "voice": {"file_id": "v1", "duration": 3, "mime_type": "audio/ogg"},
        "from": {"id": RAHUL, "first_name": "Rahul"},
        "chat": {"id": CHAT, "type": "supergroup", "title": TITLE}}}]

    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        raise AssertionError(method)
    tg = Telegram("tok", [OWNER], app.store)
    tg.bot_username = "solusbot"
    tg._post = post
    items = _run(tg.poll())
    assert len(items) == 1 and items[0]["mentioned"] is True
    assert items[0]["voice_file_id"] == "v1"
    # a stranger's voice note in the same group is not addressed to it
    updates.append({"update_id": 2, "message": {
        "message_id": 2, "date": int(time.time()),
        "voice": {"file_id": "v2", "duration": 3, "mime_type": "audio/ogg"},
        "from": {"id": STRANGER, "first_name": "Ann"},
        "chat": {"id": CHAT, "type": "supergroup", "title": TITLE}}})
    assert _run(tg.poll()) == []
    srv.stop()
