"""WhatsApp door, voice ask: the note replaces the text, and the turn is
not then called empty.

Measured 12-17 on the WhatsApp door: with the front-turn backstop in place
the audio post does go out, but the empty-reply guard then fires because the
backstop returned "", and the product posts "That one came back empty and
nothing ran" right after the voice note it just sent. The ask was answered;
the second line says it was not.
"""
import asyncio

import pytest

from test_core import make_app
from stick import tts as TTS
from stick import whatsapp as W
from stick.whatsapp import CHANNEL, ChannelTG

ASK = "reply to me as a voice note please"


def _drive(tmp_path, monkeypatch, front_text):
    async def fake(text, cfg, trace=None, **kw):
        return (b"AUDIO", "mp3")

    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv = make_app(tmp_path, {"front": [{"content": front_text}] * 6,
                                  "worker": [{"content": "done"}] * 4})
    wa = W.WhatsApp({"phone_id": "p", "token": "t"}, app.store)
    wa.to = "919000000001"
    spoken, posts = [], []

    async def upload(audio, mime, name):
        spoken.append(("upload", len(audio)))
        return "media1"

    async def post(p):
        if p.get("type") == "text":
            posts.append(p["text"]["body"])
        else:
            posts.append(p.get("type"))
        return {"messages": [{"id": "wamid.1"}]}

    wa._upload = upload
    wa._post = post
    app.tg = ChannelTG(app.tg, wa, default="telegram")
    token = CHANNEL.set("whatsapp")
    try:
        asyncio.run(app.handle({"text": ASK, "message_id": 970}))
        asyncio.run(asyncio.sleep(0.4))
    finally:
        CHANNEL.reset(token)
        srv.stop()
    return spoken, posts


def test_wa_voice_ask_posts_audio_and_no_text(tmp_path, monkeypatch):
    spoken, posts = _drive(tmp_path, monkeypatch, "MODEL ANSWER")
    assert spoken == [("upload", 5)], spoken
    assert "audio" in posts, posts
    assert "MODEL ANSWER" not in posts, posts
    assert not [p for p in posts if isinstance(p, str) and "nothing ran" in p], posts


def test_wa_text_turn_still_says_nothing_ran(tmp_path, monkeypatch):
    """The guard still fires when nothing was spoken: the fix is scoped to
    turns that actually sent voice."""
    spoken, posts = _drive(tmp_path, monkeypatch, "")
    assert spoken == [], spoken
    # THE WORDING MOVED ON PURPOSE (main, 12-18): "nothing ran" describes the
    # effect and leaves him wondering whether the product dropped his message
    # or the model failed. On a turn where he typed something and got nothing
    # back, the cause is what he needs, so the line names the model. This is a
    # decision, not a drift - do not quietly revert it to the shorter phrase.
    assert [p for p in posts if isinstance(p, str)
            and "The model answered nothing that time" in p], posts
