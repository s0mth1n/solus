"""Voice notes in: the transcription path ported from nanobot (asr.py).

The behaviour that matters is the one the source proves: a key that is wrong
is not retried, a service that is busy is retried with backoff, a note that is
too big never leaves the box, and a missing transcript is a plain reason
rather than silence or a stack trace.
"""
import asyncio
import types

import pytest

from solus import asr
import solus.agent as A


class P:
    """A provider entry as config.py builds it."""

    def __init__(self, name, base_url="", model="", key="k"):
        self.name = name
        self.base_url = base_url
        self.model = model
        self.api_key_env = "NO_KEY_ENV"   # no env var is read: the key is stated here
        self._key = key

    def api_key(self):
        return self._key


def cfg(**kw):
    base = dict(providers=(), asr=None, asr_language="",
                voice_max_mb=25, voice_max_seconds=900)
    base.update(kw)
    return types.SimpleNamespace(**base)


def _fake_post(monkeypatch, responses):
    """Stand in for the multipart upload; records every call."""
    calls = []

    async def post(url, headers, filename, blob, mime, model, language="",
                   prompt="", **kw):
        calls.append({"url": url, "filename": filename, "mime": mime,
                      "model": model, "language": language,
                      "prompt": prompt, "size": len(blob)})
        return responses[min(len(calls) - 1, len(responses) - 1)]
    monkeypatch.setattr(asr, "_post", post)
    monkeypatch.setattr(asr, "BACKOFF", (0, 0, 0))
    return calls


def test_no_key_means_no_plan():
    assert asr.resolve(cfg()) is None


def test_groq_key_he_already_has_is_enough():
    """The comparison's gap was 'no voice notes'; a key he already holds is
    the whole fix - Groq's free whisper-large-v3 is the default."""
    plan = asr.resolve(cfg(providers=[P("groq")]))
    assert plan is not None
    assert plan.provider == "groq"
    assert plan.model == "whisper-large-v3"
    assert plan.endpoint == "https://api.groq.com/openai/v1/audio/transcriptions"


def test_explicit_asr_wins_and_endpoint_is_not_doubled():
    explicit = P("nim-asr", base_url="https://integrate.api.nvidia.com/v1",
                 model="nvidia/parakeet-ctc-1.1b-asr")
    plan = asr.resolve(cfg(asr=explicit, providers=[P("groq")]))
    assert plan.provider == "nvidia"
    assert plan.model == "nvidia/parakeet-ctc-1.1b-asr"
    done = P("x", base_url="https://x.test/v1/audio/transcriptions", model="m")
    assert asr.resolve(cfg(asr=done)).endpoint == \
        "https://x.test/v1/audio/transcriptions"


def test_explicit_asr_with_only_a_key_defaults_to_groq():
    plan = asr.resolve(cfg(asr=P("asr", key="k")))
    assert plan.provider == "groq" and plan.model == "whisper-large-v3"


def test_format_and_mime_for_a_telegram_voice_note():
    assert asr.ext_for("audio/ogg") == "ogg"
    assert asr.ext_for("audio/ogg; codecs=opus") == "ogg"
    assert asr.ext_for("audio/mpeg") == "mp3"
    assert asr.ext_for("", "note.oga") == "ogg"
    assert asr.mime_for("note.oga") == "audio/ogg"
    assert asr.mime_for("note.mp3") == "audio/mpeg"
    assert asr.mime_for("note.weba") == "audio/webm"
    assert asr.mime_for("", "audio/ogg") == "audio/ogg"


def test_transcript_comes_back_trimmed(monkeypatch):
    calls = _fake_post(monkeypatch, [(200, b'{"text": "  book the cab  "}')])
    text, why = asyncio.run(asr.transcribe(
        b"OggS" * 10, cfg(providers=[P("groq")]), filename="voice.ogg",
        mime="audio/ogg"))
    assert (text, why) == ("book the cab", None)
    assert calls[0]["filename"] == "voice.ogg"
    assert calls[0]["mime"] == "audio/ogg"
    assert calls[0]["model"] == "whisper-large-v3"


def test_language_hint_is_sent_when_set(monkeypatch):
    calls = _fake_post(monkeypatch, [(200, b'{"text": "haan"}')])
    asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")],
                                            asr_language="hi")))
    assert calls[0]["language"] == "hi"


def test_rate_limit_is_retried_then_succeeds(monkeypatch):
    calls = _fake_post(monkeypatch, [(429, b"{}"), (503, b"{}"),
                                     (200, b'{"text": "done"}')])
    text, why = asyncio.run(asr.transcribe(b"OggS",
                                           cfg(providers=[P("groq")])))
    assert (text, why) == ("done", None) and len(calls) == 3


def test_a_bad_key_is_not_retried(monkeypatch):
    calls = _fake_post(monkeypatch, [(401, b'{"error": "bad key"}')])
    text, why = asyncio.run(asr.transcribe(b"OggS",
                                           cfg(providers=[P("groq")])))
    assert (text, why) == ("", "auth") and len(calls) == 1


def test_a_service_that_never_answers_gives_up_after_four_attempts(monkeypatch):
    calls = _fake_post(monkeypatch, [(500, b"")])
    text, why = asyncio.run(asr.transcribe(b"OggS",
                                           cfg(providers=[P("groq")])))
    assert (text, why) == ("", "unavailable") and len(calls) == 4


def test_transport_errors_are_retried(monkeypatch):
    calls = []

    async def post(*a, **kw):
        calls.append(1)
        if len(calls) < 2:
            raise OSError("connection reset")
        return 200, b'{"text": "hi"}'
    monkeypatch.setattr(asr, "_post", post)
    monkeypatch.setattr(asr, "BACKOFF", (0, 0, 0))
    assert asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")]))) \
        == ("hi", None)


def test_a_note_over_the_cap_never_leaves_the_box(monkeypatch):
    calls = _fake_post(monkeypatch, [(200, b'{"text": "x"}')])
    blob = b"O" * (26 * 1024 * 1024)
    text, why = asyncio.run(asr.transcribe(blob, cfg(providers=[P("groq")])))
    assert (text, why) == ("", "too_big") and calls == []


def test_a_note_longer_than_the_cap_is_refused_before_upload(monkeypatch):
    calls = _fake_post(monkeypatch, [(200, b'{"text": "x"}')])
    text, why = asyncio.run(asr.transcribe(
        b"OggS", cfg(providers=[P("groq")]), seconds=901))
    assert (text, why) == ("", "too_long") and calls == []


def test_no_speech_and_malformed_answers_are_reasons(monkeypatch):
    _fake_post(monkeypatch, [(200, b'{"text": "   "}')])
    assert asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")]))) \
        == ("", "empty")
    _fake_post(monkeypatch, [(200, b"<html>nope</html>")])
    assert asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")]))) \
        == ("", "malformed")


def test_no_key_sends_nothing(monkeypatch):
    calls = _fake_post(monkeypatch, [(200, b'{"text": "x"}')])
    assert asyncio.run(asr.transcribe(b"OggS", cfg())) == ("", "no_key")
    assert calls == []


def test_empty_blob_is_empty_not_an_upload(monkeypatch):
    calls = _fake_post(monkeypatch, [(200, b'{"text": "x"}')])
    assert asyncio.run(asr.transcribe(b"", cfg(providers=[P("groq")]))) \
        == ("", "empty")
    assert calls == []


@pytest.mark.parametrize("reason", sorted(asr.PLAIN))
def test_every_reason_has_words_he_can_read(reason):
    words = asr.plain(reason)
    assert words and words[0].isupper() and words.endswith(("?", "."))
    assert "Traceback" not in words


def test_unknown_reason_still_says_something():
    assert asr.plain("nonsense") == asr.PLAIN["unavailable"]
    assert asr.plain(None) == asr.PLAIN["empty"]


class _Tg:
    def __init__(self, blob=b"OggSvoice"):
        self.blob = blob
        self.fetched = []

    async def file_bytes(self, fid):
        self.fetched.append(fid)
        return self.blob


class _Voice(A.Solus):
    """Only the attributes _voice touches; no store, no model, no Telegram."""

    def __init__(self, config, tg, transcript="", reason=None):
        self.cfg = config
        self.tg = tg
        self.said, self.turned = [], []
        self._voice_in, self._asr_reason = set(), reason
        self._voice_seconds, self._voice_mime = 0, ""
        self._transcript = transcript

    async def _say(self, text, **kw):
        self.said.append(text)

    async def _transcribe(self, ogg):
        return self._transcript

    async def _front_turn(self, text, reply_to=None, **kw):
        self.turned.append((text, reply_to))

    def trace(self, *a, **kw):
        pass


def test_a_voice_note_with_no_key_tells_him_plainly():
    tg = _Tg()
    app = _Voice(cfg(), tg)
    asyncio.run(app._voice({"voice_file_id": "v1", "message_id": 7}))
    assert tg.fetched == []            # nothing downloaded for nothing
    assert "speech-to-text" in app.said[0]
    assert app.turned == []


def test_the_transcript_is_what_the_turn_reads():
    app = _Voice(cfg(providers=[P("groq")]), _Tg(), transcript="book the cab")
    asyncio.run(app._voice({"voice_file_id": "v1", "message_id": 8,
                            "voice_duration": 4, "voice_mime": "audio/ogg"}))
    assert app.turned == [("book the cab", 8)]
    assert 8 in app._voice_in and app._voice_seconds == 4
    assert app.said == []


def test_an_empty_transcript_says_why():
    app = _Voice(cfg(providers=[P("groq")]), _Tg(), transcript="",
                 reason="too_big")
    asyncio.run(app._voice({"voice_file_id": "v1", "message_id": 9}))
    assert app.said == [asr.PLAIN["too_big"]]
    assert app.turned == []
