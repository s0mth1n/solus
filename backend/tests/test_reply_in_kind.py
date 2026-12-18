"""Reply in the way he spoke: a voice note gets a spoken reply, a typed
message never does, and the words come beside the note only when a listener
would lose something.

Driven through the real front door with a fake TTS (it records what was
asked) and the test transport (it records what was sent).
"""
import asyncio
import types

from solus import tts
from test_core import make_app


def _app(tmp_path, script, monkeypatch, transcript="what time is my flight"):
    app, srv = make_app(tmp_path, script)
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")
    spoken = []

    async def file_bytes(fid):
        return b"ogg-in"

    async def transcribe(b):
        return transcript

    async def synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                    language="", want=None):
        spoken.append({"text": text, "language": language, "voice": voice})
        return b"OggSaudio", "ogg"

    async def send_voice(a, ext="ogg", caption="", reply_to=None):
        app.tg.sent.append(("voice", caption, reply_to))
        return True

    app.tg.file_bytes = file_bytes
    app.tg.send_voice = send_voice
    app._transcribe = transcribe
    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    return app, srv, spoken


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.4)
    asyncio.run(asyncio.wait_for(go(), timeout=60))


def _voices(app):
    return [t for t in app.tg.sent if t[0] == "voice"]


def _texts(app):
    return [t[1] for t in app.tg.sent if t[0] == "text"]


def test_a_voice_note_gets_a_voice_note_and_no_wall_of_text(tmp_path,
                                                            monkeypatch):
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Your flight lands at six tonight, and the hotel is "
                    "booked."}]}, monkeypatch)
    _go(app, {"voice_file_id": "v1", "message_id": 61, "text": ""})
    assert len(_voices(app)) == 1
    assert spoken[0]["text"] == ("Your flight lands at six tonight, and the "
                                "hotel is booked.")
    # nothing written: there is no number or link in it to lose
    assert not [t for t in _texts(app) if "hotel" in t]
    srv.stop()


def test_a_one_line_ack_comes_back_written(tmp_path, monkeypatch):
    """Mirroring is for an answer with substance. A spoken "done" costs more
    attention than it saves, so the ack stays text even though the note came
    in as speech (main, 12-18)."""
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Done, it is booked."}]}, monkeypatch)
    _go(app, {"voice_file_id": "v1b", "message_id": 611, "text": ""})
    assert _voices(app) == [] and spoken == []
    assert any("booked" in t for t in _texts(app))
    srv.stop()


def test_the_words_come_beside_the_note_when_a_number_is_in_them(
        tmp_path, monkeypatch):
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Booked for 7:40 pm at gate C12."}]}, monkeypatch)
    _go(app, {"voice_file_id": "v2", "message_id": 62, "text": ""})
    assert len(_voices(app)) == 1
    assert any("7:40" in t for t in _texts(app))     # the number is written
    assert "7:40" in spoken[0]["text"]               # and it is also spoken
    srv.stop()


def test_an_approval_card_is_not_spoken(tmp_path, monkeypatch):
    """A card is the answer, and a card is read. When an approval card went
    out for this message the reply stays text even though the note came in as
    speech, because a spoken paraphrase is a second answer to one message in a
    form he cannot press (main, 12-18)."""
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Your flight lands at six tonight, and the hotel is "
                    "booked."}]}, monkeypatch)
    app.__dict__["_approval_acked_mids"] = {66}
    _go(app, {"voice_file_id": "v6", "message_id": 66, "text": ""})
    assert _voices(app) == [] and spoken == []
    srv.stop()


def test_a_typed_message_never_gets_a_voice_note(tmp_path, monkeypatch):
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Done, it is booked."}]}, monkeypatch)
    _go(app, {"text": "read that back to me", "message_id": 63})
    assert spoken == [] and _voices(app) == []
    assert any("booked" in t for t in _texts(app))
    srv.stop()


def test_a_link_is_written_not_spoken(tmp_path, monkeypatch):
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Here it is: https://example.com/invoice/42"}]}, monkeypatch)
    _go(app, {"voice_file_id": "v4", "message_id": 64, "text": ""})
    # a link is written only (main, 12-18): a spoken "a link" is worse than
    # the text, and the URL is the thing he has to tap
    assert _voices(app) == [] and spoken == []
    assert any("https://example.com/invoice/42" in t for t in _texts(app))
    srv.stop()


def test_when_the_voice_path_fails_the_text_still_goes(tmp_path, monkeypatch):
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Done, it is booked."}]}, monkeypatch)

    async def broken(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                     language="", want=None):
        return None
    monkeypatch.setattr(tts, "synthesize", broken)
    _go(app, {"voice_file_id": "v5", "message_id": 65, "text": ""})
    assert _voices(app) == []
    assert any("booked" in t for t in _texts(app))
    srv.stop()


def test_a_worker_result_for_a_voice_note_is_spoken_once(tmp_path,
                                                         monkeypatch):
    app, srv, spoken = _app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task", {
            "title": "check the fare", "brief": "look up the fare"})]},
            {"content": "On it."}],
        "worker": [{"content": "The fare is 4,850 rupees."}],
    }, monkeypatch)
    _go(app, {"voice_file_id": "v6", "message_id": 66, "text": ""})
    async def settle():
        for _ in range(40):
            await asyncio.sleep(0.1)
            if [s for s in spoken if "4,850" in s["text"]]:
                return
    asyncio.run(settle())
    hits = [s for s in spoken if "4,850" in s["text"]]
    assert len(hits) == 1, spoken            # spoken when it lands, once
    assert any("4,850" in t for t in _texts(app))   # the number is written too
    srv.stop()
