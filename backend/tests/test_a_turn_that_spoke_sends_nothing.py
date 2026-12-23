"""A turn that already answered out loud must not then say, in text, that it
failed. The voice backstop returns "" to replace the text, and the last-resort
branch read that empty reply as a failed turn - so he heard the answer and then
read "I didn't get a usable answer out of that one. Say it once more and I'll
run it." The WhatsApp door got this guard in 81ab0d92; the front door's
last-resort branch is a different branch and had none."""
import asyncio
import types

from stick import tts
from stick.agent import _EMPTY_ANSWER_LINE
from test_core import make_app

ASK = "what time is the match? say it out loud"
ANSWER = "The match is at seven in the evening at the Badminton court."


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def test_a_turn_that_answered_by_voice_sends_no_text(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": ANSWER}]})
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                    language="", want=None):
        return b"OggSaudio", "ogg"

    async def send_voice(a, ext="ogg", caption="", reply_to=None,
                         chat_id=None):
        app.tg.sent.append(("voice", caption, reply_to))
        return True

    app.tg.send_voice = send_voice
    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    try:
        _run(app.handle({"text": ASK, "message_id": 1}))
        voices = [t for t in app.tg.sent if t[0] == "voice"]
        texts = [t[1] for t in app.tg.sent if t[0] == "text"]
        assert voices, app.tg.sent          # he was answered out loud
        assert texts == [], texts           # and told nothing else
    finally:
        srv.stop()


def test_a_later_turn_is_still_never_silent(tmp_path, monkeypatch):
    """The other direction, and the reason this is keyed on the message id and
    not on a flag: _spoke_this_turn is set once and stays set for the life of
    the process, so a flag-shaped guard would go quiet here - the first voice
    note of the day would silence the never-silent line for every turn after
    it. The next message, which nobody answered, must still get its line."""
    # KEYED (12-17), and message 2's answer is a CALLABLE on purpose: that
    # turn answers nothing, and the product retries an empty completion before
    # it gives up, so how many calls it takes is the product's number, not
    # this fixture's. With one shared list the empty step was repeated until
    # the turn gave up - measured 12 calls - and the test was green through
    # that loop rather than through the line it exists to check.
    app, srv = make_app(tmp_path, {"front": {
        1: [{"content": ANSWER}],
        2: [lambda body: {"content": ""}],
    }})
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                    language="", want=None):
        return b"OggSaudio", "ogg"

    async def send_voice(a, ext="ogg", caption="", reply_to=None,
                         chat_id=None):
        app.tg.sent.append(("voice", caption, reply_to))
        return True

    app.tg.send_voice = send_voice
    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    try:
        _run(app.handle({"text": ASK, "message_id": 1}))
        assert [t for t in app.tg.sent if t[0] == "voice"], app.tg.sent
        assert [t for t in app.tg.sent if t[0] == "text"] == [], app.tg.sent
        _run(app.handle({"text": "and the second court?", "message_id": 2}))
        texts = [t[1] for t in app.tg.sent if t[0] == "text"]
        assert len(texts) == 1, texts
        # A LATER TURN IS STILL NEVER SILENT, AND IT NAMES THE CAUSE (12-17).
        # This pinned "Say it once more", the vaguer line the empty-answer fix
        # replaced: it blamed nothing in particular and read like a rate limit
        # when nothing was cooling off. The property is the same one - a turn
        # with nothing to show still says so - so the assertion is the line
        # that says it, taken from the product rather than typed here, and it
        # is equality rather than "not empty": a test that accepts any
        # non-empty string passes on the old wrong sentence too.
        assert texts[0] == _EMPTY_ANSWER_LINE, texts
    finally:
        srv.stop()
