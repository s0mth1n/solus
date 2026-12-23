"""The voice note leaves through the funnel, and its words are guarded
before they are spoken.

Measured on current main (12-17): tests/test_outgoing.py's bypass scan found
agent.py::_voice_backstop::send_voice, because the backstop called the
transport directly. Routing it is half the fix - _say never sees these words
(the note replaces the text), so a backstop that only changed the call would
still speak whatever the model wrote, with no guard having read it. A voice
note cannot be edited after it is sent.
"""
import asyncio

from test_core import make_app, run
from stick import tts as TTS

ASK = "reply to me as a voice note please"
RAW = "Task #42 is done. The project scores 52 out of 100."


def _engine(monkeypatch, name="edge"):
    """A host with a speech engine, declared rather than discovered.

    These tests used to rely on whatever the box had. tts.engines() appends
    "edge" whenever `import edge_tts` succeeds, so on a host with that package
    the backstop reached the guard and the tests measured it, and on a host
    without it the backstop stopped at `_tts.engine(cfg)` and nothing was
    synthesized at all (voice_backstop_no_engine). The reds in the sweep were
    the second kind. Declaring the engine here makes the test measure the guard
    on every host instead of measuring the host - which is why this helper must
    not be deleted as redundant on a box that happens to have edge_tts.
    `engines` is patched as well as `engine`, because voice_plan reads engines,
    not engine().
    """
    monkeypatch.setattr(TTS, "engines", lambda cfg: [name])
    monkeypatch.setattr(TTS, "engine", lambda cfg: name)


def _app(tmp_path, answer=RAW):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    state = {"spoken": [], "texts": [], "voice": 0, "synthesized": []}
    orig_send = app.tg.send

    async def send(t, *a, **k):
        state["texts"].append(str(t))
        return await orig_send(t, *a, **k)

    async def voice(audio, ext="ogg", caption="", reply_to=None):
        state["voice"] += 1
        state["spoken"].append(len(audio))
        return True

    app.tg.send = send
    app.tg.send_voice = voice
    return app, srv, state


def _drive(app, text=ASK):
    asyncio.run(app.handle({"text": text, "message_id": 980}))
    asyncio.run(asyncio.sleep(0.4))


def test_the_spoken_words_have_been_through_the_guards(tmp_path, monkeypatch):
    heard = []

    async def fake(text, cfg, trace=None, **kw):
        heard.append(text)
        return (b"AUDIO", "mp3")

    monkeypatch.setattr(TTS, "synthesize", fake)
    _engine(monkeypatch)
    app, srv, state = _app(tmp_path)
    try:
        _drive(app)
    finally:
        srv.stop()
    assert heard, "nothing was synthesized"
    said = heard[0]
    # the fabricated id and the wrong score are what the model wrote; the
    # guards are what he hears instead
    assert "#42" not in said, said
    assert "52 out of 100" not in said, said
    assert "not from a run" in said, said
    assert state["spoken"] == [5], state["spoken"]
    # the note replaced the text: a voice reply that also sent the words
    # would be the double-reply defect in a new coat
    assert not [t for t in state["texts"] if "not from a run" in t], \
        state["texts"]


def test_the_voice_send_is_the_funnels_not_the_transports(tmp_path,
                                                          monkeypatch):
    async def fake(text, cfg, trace=None, **kw):
        return (b"AUDIO", "mp3")

    monkeypatch.setattr(TTS, "synthesize", fake)
    _engine(monkeypatch)
    app, srv, state = _app(tmp_path)
    calls = []
    real = app._say_voice

    async def spy(audio, ext="ogg", caption="", guard_key=None, **kw):
        calls.append((len(audio), ext, kw.get("reply_to")))
        return await real(audio, ext, caption, guard_key, **kw)

    app._say_voice = spy
    try:
        _drive(app)
    finally:
        srv.stop()
    assert calls == [(5, "mp3", 980)], calls
    assert state["voice"] == 1, state["voice"]


def test_a_failed_synthesis_still_sends_the_guarded_text(tmp_path,
                                                         monkeypatch):
    async def boom(text, cfg, trace=None, **kw):
        raise RuntimeError("edge is down")

    monkeypatch.setattr(TTS, "synthesize", boom)
    _engine(monkeypatch)
    app, srv, state = _app(tmp_path)
    traces = []
    app.trace = (lambda name, **kw: traces.append(name)) if not hasattr(
        app, "trace") else app.trace
    try:
        _drive(app)
    finally:
        srv.stop()
    assert state["voice"] == 0, state["voice"]
    assert [t for t in state["texts"] if "not from a run" in t], state["texts"]
    assert not [t for t in state["texts"] if "52 out of 100" in t], state["texts"]


def test_the_speak_tool_speaks_guarded_words(tmp_path, monkeypatch):
    """The model-chosen path had the same hole the backstop had: the tool
    synthesized the words as written, so the WhatsApp door (where the tool
    is how a note actually gets sent) spoke unguarded text."""
    heard = []

    async def fake(text, cfg, trace=None, **kw):
        heard.append(text)
        return (b"AUDIO", "mp3")

    monkeypatch.setattr(TTS, "synthesize", fake)
    _engine(monkeypatch)
    app, srv, state = _app(tmp_path)
    from stick import agent as AG
    from stick import tools as T
    tok = AG._TURN_TEXT.set(ASK)
    try:
        res = run(T._speak({"text": RAW}, None, app))
    finally:
        AG._TURN_TEXT.reset(tok)
        srv.stop()
    assert "sent as a voice note" in res, res
    assert heard, "nothing was synthesized"
    assert "#42" not in heard[0], heard[0]
    assert "52 out of 100" not in heard[0], heard[0]


def test_the_whatsapp_door_speaks_guarded_words(tmp_path, monkeypatch):
    """The WhatsApp door routes voice through the same funnel; measured on
    that door so a Telegram-only fix cannot look done."""
    import asyncio as _a

    from stick import whatsapp as W
    from stick.whatsapp import CHANNEL, ChannelTG

    heard = []

    async def fake(text, cfg, trace=None, **kw):
        heard.append(text)
        return (b"AUDIO", "mp3")

    monkeypatch.setattr(TTS, "synthesize", fake)
    _engine(monkeypatch)
    app, srv = make_app(tmp_path, {"front": [{"content": RAW}] * 6,
                                  "worker": [{"content": "done"}] * 4})
    wa = W.WhatsApp({"phone_id": "p", "token": "t"}, app.store)
    wa.to = "919000000001"
    posted = []

    async def upload(audio, mime, name):
        return "media1"

    async def post(p):
        posted.append(p.get("type"))
        return {"messages": [{"id": "wamid.1"}]}

    wa._upload = upload
    wa._post = post
    app.tg = ChannelTG(app.tg, wa, default="telegram")
    token = CHANNEL.set("whatsapp")
    try:
        _a.run(app.handle({"text": ASK, "message_id": 981}))
        _a.run(_a.sleep(0.4))
    finally:
        CHANNEL.reset(token)
        srv.stop()
    assert "audio" in posted, posted
    assert heard, "nothing was synthesized"
    # the WhatsApp door already runs the id scrubber before the reply
    # reaches the backstop, so the id is not the pin here: the score
    # correction and its disclosure are what only the funnel adds
    assert "not from a run" in heard[0], heard[0]
