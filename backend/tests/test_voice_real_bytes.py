"""The two proofs the suite never had: real bytes in, and real bytes out.

Every other voice test stands a service or an encoder in for the real one, so
the suite could pass while the pipeline could not read a real Telegram note or
write a real voice note. These tests use the bytes in tests/fixtures/voice (a
real ogg/opus recording), ffmpeg as the decoder, and - when the offline model
is installed - the local engine end to end. The encoder proof needs nothing
but ffmpeg, which the product already requires to send a spoken reply.

The local engine tests skip with a reason when no model is installed:
``python3 backend/scripts/get_asr_model.py`` fetches it, or point
SOLUS_ASR_MODEL_DIR at a folder holding the three files asr.LOCAL_FILES names.
"""
import asyncio
import json
import math
import os
import shutil
import subprocess
import types

import pytest

from solus import asr, tts

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "voice")
RECORDED = json.load(open(os.path.join(FIX, "recorded.json"), encoding="utf-8"))
MODEL = os.environ.get("SOLUS_ASR_MODEL_DIR", "") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "data", "asr")
OGG = os.path.join(FIX, "en-flight.ogg")


def _cfg(**kw):
    base = dict(data_dir="", asr_engine="local", asr_local_dir=MODEL,
                asr_language="", asr_prompt="", voice_max_mb=25,
                voice_max_seconds=900, asr=None, providers=())
    base.update(kw)
    return types.SimpleNamespace(**base)


def _local_ready():
    return asr.local_ready(_cfg())


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"),
                                  reason="no ffmpeg on this host")
needs_model = pytest.mark.skipif(
    not _local_ready(),
    reason="no local voice model (run backend/scripts/get_asr_model.py, or "
           "set SOLUS_ASR_MODEL_DIR)")


def _ogg(name="en-flight"):
    with open(os.path.join(FIX, name + ".ogg"), "rb") as f:
        return f.read()


# ---------------------------------------------------------------- bytes in
@needs_ffmpeg
def test_a_real_ogg_fixture_decodes_to_speech():
    """The fixture is ogg/opus, the container Telegram sends. Decoding it is
    the step every other inbound test skips by standing in for the upload."""
    blob = _ogg()
    assert blob[:4] == b"OggS"
    wav = asr.decode_to_wav(blob)
    samples = asr.wav_samples(wav)
    assert len(samples) > 16000                 # more than a second of audio
    loudest = max(abs(s) for s in samples)
    assert loudest > 0.05                       # speech, not a silent file
    # bytes that are not audio are refused with a reason, not passed on as an
    # empty transcript that looks like "he said nothing"
    with pytest.raises(RuntimeError):
        asr.decode_to_wav(b"this is not audio at all")


@needs_ffmpeg
@needs_model
def test_a_real_ogg_fixture_is_transcribed_end_to_end():
    """ogg/opus in -> text out, on this box, with no network."""
    said = RECORDED["en-flight"]["said"]
    text, why = asyncio.run(asr.transcribe(
        _ogg(), _cfg(), filename="voice.ogg", mime="audio/ogg", seconds=7))
    assert why is None, f"no transcript: {why} ({asr.plain(why or '')})"
    assert text, "an empty transcript is not a transcript"
    low = text.lower()
    assert "suresh" in low, f"the name in {said!r} was not heard: {text!r}"
    assert "7" in text, f"the time in {said!r} was not heard: {text!r}"


@needs_ffmpeg
@needs_model
def test_a_wav_in_works_on_the_same_path():
    """A wav (what a forwarded file or another client sends) reads too."""
    wav = asr.decode_to_wav(_ogg())
    text, why = asyncio.run(asr.transcribe(
        wav, _cfg(), filename="voice.wav", mime="audio/wav", seconds=7))
    assert why is None and "suresh" in text.lower(), (why, text)


@needs_ffmpeg
def test_a_note_with_no_model_says_so():
    """No model is a sentence he can act on, never an empty message."""
    cfg = _cfg(asr_local_dir=os.path.join(FIX, "no-such-model"))
    assert asr.resolve(cfg) is None
    text, why = asyncio.run(asr.transcribe(_ogg(), cfg, filename="voice.ogg"))
    assert (text, why) == ("", "no_local_model")
    assert "model" in asr.plain(why).lower()


def test_every_failure_reason_is_a_sentence():
    """A reason with no words would reach him as an empty reply."""
    for reason, words in asr.PLAIN.items():
        assert words and words.strip(), reason
        assert words.rstrip().endswith(("?", ".")), reason


# --------------------------------------------------------------- bytes out
@needs_ffmpeg
def test_text_out_is_a_real_ogg_opus_file():
    """The encoder proof: real wav, real ffmpeg run, and the result read back
    by a third party (ffprobe) rather than by the code that wrote it."""
    rate = 24000
    tone = types.SimpleNamespace(
        sample_rate=rate,
        samples=[0.2 * math.sin(2 * math.pi * 220 * i / rate)
                 for i in range(rate // 2)])
    wav = tts.wav_bytes(tone)
    assert wav[:4] == b"RIFF"
    blob = tts.to_opus(wav)
    assert blob[:4] == b"OggS", "Telegram only shows a voice note for ogg/opus"
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_name,sample_rate,channels", "-of", "json", "-"],
        input=blob, capture_output=True)
    assert probe.returncode == 0, probe.stderr[:200]
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream["codec_name"] == "opus"
    assert stream["channels"] == 1
    assert int(stream["sample_rate"]) == 48000


@needs_ffmpeg
@needs_model
def test_the_local_voice_engine_writes_a_voice_note():
    """The same proof through the engine itself, when its voice is installed:
    a spoken sentence becomes a real ogg/opus note, not a wav with a name."""
    voice = os.environ.get("SOLUS_TTS_MODEL_DIR", "")
    if not voice or not tts.local_files(voice):
        pytest.skip("no local voice model (set SOLUS_TTS_MODEL_DIR)")
    cfg = types.SimpleNamespace(data_dir="", voice_local_dir=voice,
                               voice_style=0, voice_speed=1.0)
    blob, ext = asyncio.run(tts._local("Sure, booked for four.", cfg))
    assert ext == "ogg" and blob[:4] == b"OggS"
    assert len(blob) > 1000, "a voice note with no audio in it"
