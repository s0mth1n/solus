"""The invented tail: a transcript is not a promise that every word was said.

docs/LONG-VOICE.md measured the shape on a real 270 s note: every split run
ended with the same sentence nobody said, character for character, and the
answer was built on it as if it were his. The sentence is the built-in
Hinglish hint's own example read back - "aaj office jaana, thoda late" - which
is what whisper does on the trailing silence of a piece.

Whisper publishes its own doubt per segment when it is asked for
verbose_json - no_speech_prob and avg_logprob - and drops a segment that has
both (whisper/transcribe.py, read 2026-12-20: skip when no_speech_prob >
no_speech_threshold, 0.6, and avg_logprob < logprob_threshold, -1.0). Solus
asks for those numbers where the endpoint publishes them and applies the same
rule, so a segment the model disowned never reaches the turn as his words.

What these tests do not prove: that this exact sentence scores below the line
on a live key. The tree holds no verbose_json recording of the 270 s note, so
the rule is pinned here and its effect on that sentence is unmeasured
(docs/LONG-VOICE.md says so in the same words).
"""
import asyncio
import json
import types

import pytest

from solus import asr


class P:
    """A provider entry as config.py builds it."""

    def __init__(self, name, base_url="", model="", key="k"):
        self.name = name
        self.base_url = base_url
        self.model = model
        self.api_key_env = "NO_KEY_ENV"
        self._key = key

    def api_key(self):
        return self._key


def cfg(**kw):
    base = dict(providers=(), asr=None, asr_language="",
                voice_max_mb=25, voice_max_seconds=900)
    base.update(kw)
    return types.SimpleNamespace(**base)


def _fake_post(monkeypatch, responses):
    """Stand in for the upload; records the response format it was asked for."""
    calls = []

    async def post(url, headers, filename, blob, mime, model, language="",
                   prompt="", response_format=""):
        calls.append({"model": model, "response_format": response_format})
        return responses[min(len(calls) - 1, len(responses) - 1)]
    monkeypatch.setattr(asr, "_post", post)
    monkeypatch.setattr(asr, "BACKOFF", (0, 0, 0))
    return calls


def _verbose(segments, whole=None):
    payload = {"text": whole if whole is not None
               else " ".join(s["text"].strip() for s in segments)}
    payload["segments"] = segments
    return 200, json.dumps(payload).encode()


HE_SAID = "Remind me to call Suresh tomorrow at 7.40 pm about the invoice"
INVENTED = "Example: aaj office jaana, thoda late"


def test_a_segment_the_model_disowned_is_not_in_the_transcript(monkeypatch):
    """The tail of a long note: the model judged it not speech and was unsure
    of the words, so it is dropped instead of becoming something he said."""
    calls = _fake_post(monkeypatch, [_verbose([
        {"text": " " + HE_SAID, "no_speech_prob": 0.02, "avg_logprob": -0.11},
        {"text": " " + INVENTED, "no_speech_prob": 0.97,
         "avg_logprob": -1.62},
    ])])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")]),
                                           filename="voice.ogg"))
    assert (text, why) == (HE_SAID, None)
    assert INVENTED not in text
    assert calls[0]["response_format"] == "verbose_json"


def test_a_quiet_passage_the_model_was_sure_of_is_kept(monkeypatch):
    """High no_speech_prob on its own is not enough: a confident passage the
    model thought was quiet is still his words (whisper keeps it too)."""
    _fake_post(monkeypatch, [_verbose([
        {"text": HE_SAID, "no_speech_prob": 0.91, "avg_logprob": -0.22},
    ])])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")])))
    assert (text, why) == (HE_SAID, None)


def test_an_unsure_segment_it_thought_was_speech_is_kept(monkeypatch):
    """Low no_speech_prob on its own is not enough either: a word it half
    heard is not an invention, and dropping it loses what he said."""
    _fake_post(monkeypatch, [_verbose([
        {"text": "call Suresh at 7.40", "no_speech_prob": 0.11,
         "avg_logprob": -1.9},
    ])])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")])))
    assert (text, why) == ("call Suresh at 7.40", None)


def test_a_segment_with_no_numbers_is_kept(monkeypatch):
    """Nothing to judge it by means his words stay, not that they go."""
    _fake_post(monkeypatch, [_verbose([{"text": HE_SAID}])])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")])))
    assert (text, why) == (HE_SAID, None)


def test_every_segment_disowned_is_no_speech_not_an_invention(monkeypatch):
    _fake_post(monkeypatch, [_verbose([
        {"text": INVENTED, "no_speech_prob": 0.99, "avg_logprob": -1.8},
        {"text": "Thanks for watching", "no_speech_prob": 0.95,
         "avg_logprob": -1.4},
    ])])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")])))
    assert (text, why) == ("", "no_speech")


def test_a_provider_that_refuses_the_format_still_hears_the_note(monkeypatch):
    """An endpoint that does not know verbose_json answers 400. That is our
    request being wrong, not his note, so the same audio goes again plainly
    instead of him being told the note was rejected."""
    calls = _fake_post(monkeypatch, [
        (400, b'{"error":{"message":"unsupported response_format"}}'),
        (200, b'{"text": "book the cab"}'),
    ])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")])))
    assert (text, why) == ("book the cab", None)
    assert [c["response_format"] for c in calls] == ["verbose_json", ""]


def test_a_plain_answer_to_a_verbose_request_is_read_as_text(monkeypatch):
    """An endpoint that ignores the format answers with text alone; that is a
    transcript, not a note with nothing in it."""
    _fake_post(monkeypatch, [(200, b'{"text": "  book the cab  "}')])
    text, why = asyncio.run(asr.transcribe(b"OggS", cfg(providers=[P("groq")])))
    assert (text, why) == ("book the cab", None)


def test_a_provider_without_segments_is_never_asked_for_them(monkeypatch):
    """A model that is not whisper is asked for plain text: the format is only
    requested where it is published."""
    parakeet = P("nim-asr", base_url="https://integrate.api.nvidia.com/v1",
                 model="nvidia/parakeet-ctc-1.1b-asr")
    calls = _fake_post(monkeypatch, [(200, b'{"text": "haan"}')])
    asyncio.run(asr.transcribe(b"OggS", cfg(asr=parakeet)))
    assert calls[0]["response_format"] == ""


def test_the_local_engine_has_no_segments_to_judge(monkeypatch):
    """The offline engine returns one text with no per-segment numbers, so the
    rule cannot reach it - which is why it is the cloud path's, and why a box
    with a key prefers the cloud path for a long note (docs/ASR-LOCAL.md)."""
    plan = asr.Asr(provider="local", base_url="", model="whisper", key="",
                   engine="local", local_dir="/nowhere")
    assert plan.verbose is False
