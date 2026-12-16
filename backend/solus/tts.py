"""Text to speech for voice-note replies (survey 8). Stdlib plus httpx.

Engines, and ``synthesize`` walks them in order until one speaks:
  1. ``local`` - sherpa-onnx (Apache-2.0, k2-fsa/sherpa-onnx) running a
     Supertonic voice (MIT, Copyright (c) 2025 Supertone Inc.) out of the
     voice folder (default ``<data>/tts``). Offline, no key, no account,
     nothing that can rate-limit him. Its own text frontend reads numbers,
     dates and currency, so "7:40" is spoken instead of dropped; a
     lexicon-only frontend skips every word it does not know, which is why
     the piper voices are not the default here (see HOSTING.md).
  2. ``keyed`` - an OpenAI-compatible ``/audio/speech`` endpoint, only when
     the owner configured cfg.tts (a key he already holds). Explicit config
     goes first: it is the voice he chose.
  3. ``edge`` - the optional ``edge-tts`` package when it is installed on the
     host (free, no account, but a network service).
One engine's failure is not a silent reply: the next one is tried, and every
failure leaves one trace line. No engine at all means the text reply goes out
as always.

The voice note is Ogg/Opus (what Telegram shows as a real voice note, not a
file), so the encoder is ffmpeg or opusenc; with neither, speech returns None
and the reply is text.
"""
from __future__ import annotations

import array
import asyncio
import functools
import glob
import io
import os
import re
import subprocess
import sys
import wave

DEFAULT_VOICE = "en-IN-NeerjaNeural"   # the edge-tts voice, kept as before
CHUNK = 2000
SHORT = 300          # at or under this a reply is spoken whole
ONE_LINER = 220      # the spoken part of a long reply
LONG = 700           # a typed reply at least this long also gets a voice note
THREADS = 1          # onnxruntime threads: one core on a small host
ENCODE_TIMEOUT = 30  # seconds for the wav -> opus step

# The files a Supertonic voice folder holds. The int8 build is the small one
# and the default; the globs accept the fp32 build too.
LOCAL_FILES = (
    ("duration_predictor", ("duration_predictor*.onnx",)),
    ("text_encoder", ("text_encoder*.onnx",)),
    ("vector_estimator", ("vector_estimator*.onnx",)),
    ("vocoder", ("vocoder*.onnx",)),
    ("tts_json", ("tts.json",)),
    ("unicode_indexer", ("unicode_indexer.bin",)),
    ("voice_style", ("voice*.bin",)),
)

# ffmpeg first (it is on most hosts), then opusenc (opus-tools, much smaller).
OPUS_CMDS = (
    ("ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
     "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "32k",
     "-f", "ogg", "pipe:1"),
    ("opusenc", "--quiet", "--bitrate", "32", "-", "-"),
)

_CACHE: dict = {}     # voice folder -> loaded OfflineTts


def chunks(text: str, size: int = CHUNK) -> list[str]:
    """Split on sentence ends, then spaces; never inside a word."""
    text = (text or "").strip()
    out: list[str] = []
    while len(text) > size:
        cut = max(text.rfind(m, 0, size) for m in (". ", "? ", "! ", "\n"))
        if cut < size // 3:
            cut = text.rfind(" ", 0, size)
        cut = size if cut <= 0 else cut + 1
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        out.append(text)
    return [c for c in out if c]


# --------------------------------------------------------------- local voice
def local_dir(cfg) -> str:
    """Where the voice model lives: voice_local_dir, else <data>/tts."""
    set_dir = str(getattr(cfg, "voice_local_dir", "") or "").strip()
    if set_dir:
        return set_dir
    data = str(getattr(cfg, "data_dir", "") or "").strip()
    return os.path.join(data, "tts") if data else ""


def local_files(folder: str) -> dict | None:
    """The model's files as {config field: path}, or None if any is missing."""
    if not folder or not os.path.isdir(folder):
        return None
    found = {}
    for field, patterns in LOCAL_FILES:
        hit = ""
        for pattern in patterns:
            hits = sorted(glob.glob(os.path.join(folder, pattern)))
            if hits:
                hit = hits[0]
                break
        if not hit:
            return None
        found[field] = hit
    return found


def local_ready(cfg) -> bool:
    """True when a voice folder is complete and sherpa-onnx is importable."""
    if local_files(local_dir(cfg)) is None:
        return False
    try:
        import sherpa_onnx  # noqa: F401
    except Exception:
        return False
    return True


def _load(folder: str):
    """The loaded engine for this folder, built once and kept."""
    tts = _CACHE.get(folder)
    if tts is not None:
        return tts
    import sherpa_onnx
    files = local_files(folder)
    if files is None:
        raise RuntimeError("no voice model in " + folder)
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            supertonic=sherpa_onnx.OfflineTtsSupertonicModelConfig(**files),
            num_threads=THREADS, provider="cpu"),
        max_num_sentences=1)
    tts = sherpa_onnx.OfflineTts(cfg)
    _CACHE[folder] = tts
    return tts


def wav_bytes(audio) -> bytes:
    """The engine's float samples as a 16-bit mono WAV."""
    rate = int(getattr(audio, "sample_rate", 0) or 0)
    samples = list(getattr(audio, "samples", []) or [])
    if rate <= 0 or not samples:
        raise RuntimeError("the voice model returned no audio")
    pcm = array.array("h", [int(max(-1.0, min(1.0, float(s))) * 32767)
                            for s in samples])
    if sys.byteorder == "big":
        pcm.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def to_opus(wav: bytes) -> bytes:
    """WAV -> Ogg/Opus, the container Telegram shows as a voice note."""
    for cmd in OPUS_CMDS:
        try:
            r = subprocess.run(cmd, input=wav, capture_output=True,
                               timeout=ENCODE_TIMEOUT)
        except FileNotFoundError:
            continue
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"the opus encoder timed out ({cmd[0]})")
        if r.returncode == 0 and r.stdout[:4] == b"OggS":
            return r.stdout
        raise RuntimeError(f"{cmd[0]} could not encode opus: "
                           + r.stderr.decode("utf-8", "replace")[:120])
    raise RuntimeError("no opus encoder on this host (install ffmpeg)")


async def _local(text: str, cfg) -> tuple[bytes, str]:
    folder = local_dir(cfg)
    tts = await asyncio.to_thread(_load, folder)
    sid = int(getattr(cfg, "voice_style", 0) or 0)
    speed = float(getattr(cfg, "voice_speed", 1.0) or 1.0)
    audio = await asyncio.to_thread(
        functools.partial(tts.generate, text[:CHUNK], sid=sid, speed=speed))
    wav = await asyncio.to_thread(wav_bytes, audio)
    return await asyncio.to_thread(to_opus, wav), "ogg"


# ------------------------------------------------------------------- engines
def engines(cfg) -> list[str]:
    """Every engine that could speak right now, best first."""
    out: list[str] = []
    t = getattr(cfg, "tts", None)
    if t is not None and getattr(t, "base_url", "") and t.api_key():
        out.append("keyed")
    if local_ready(cfg):
        out.append("local")
    try:
        import edge_tts  # noqa: F401
        out.append("edge")
    except Exception:
        pass
    return out


def engine(cfg) -> str | None:
    """The engine a reply would use, or None when none is available."""
    got = engines(cfg)
    return got[0] if got else None


def one_liner(text: str) -> str:
    """First sentence (or the first ONE_LINER chars at a word edge)."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    m = re.match(r"(.{20,%d}?[.!?])(\s|$)" % ONE_LINER, t)
    if m:
        return m.group(1)
    if len(t) <= ONE_LINER:
        return t
    return t[:ONE_LINER].rsplit(" ", 1)[0].rstrip(",;:") + "."


def speakable(text: str) -> bool:
    """Code, tables and link dumps are read, not listened to."""
    t = text or ""
    if "```" in t or t.count("http") > 1 or t.count("|") > 6:
        return False
    return sum(c.isalpha() for c in t) >= 0.5 * max(len(t), 1)


_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
_CODE_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
# emoji and pictographs: the frontend would read a name or a pause for them
_PICT = re.compile("[\U0001F000-\U0001FAFF\u2190-\u27BF\u2B00-\u2BFF"
                   "\uFE0F\u200D\u20E3]")


def speech_text(text: str) -> str:
    """What is said out loud: the words, without the markup around them.

    Numbers, dates and currency are left alone - the local voice's own
    frontend reads them, and rewriting them here would only get in its way.
    """
    t = text or ""
    t = _CODE_FENCE.sub(" ", t)              # code is not spoken
    t = _MD_LINK.sub(r"\1", t)               # keep the label, drop the URL
    t = _URL.sub("a link", t)
    t = t.replace("`", "")
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", t)      # headings
    t = re.sub(r"(?m)^\s{0,3}(?:[-*+•]|\d+\.)\s+", " ", t)   # bullets
    t = re.sub(r"(?m)^\s{0,3}>\s?", "", t)           # quotes
    t = re.sub(r"[*_~]{1,3}", "", t)                 # emphasis
    t = _PICT.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def policy(mode: str | None, voice_in: bool, text: str) -> str:
    """What goes out for a reply. mode: None/'on' (a voice note in gets a
    voice note out, and a long reply gets a spoken gist), 'off', 'always'.
    Returns 'text', 'voice' (spoken whole, text as caption) or 'voice+text'
    (spoken one-liner, then the full text). A short typed reply stays text:
    a voice note per one-line answer would be noise."""
    mode = (mode or "on").lower()
    t = (text or "").strip()
    if mode == "off" or not t or not speakable(t) or not speech_text(t):
        return "text"
    if mode != "always" and not voice_in and len(t) < LONG:
        return "text"
    return "voice" if len(t) <= SHORT else "voice+text"


# -------------------------------------------------------------- remote voices
async def _keyed(text: str, cfg) -> tuple[bytes, str]:
    import httpx
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(
            cfg.base_url.rstrip("/") + "/audio/speech",
            headers={"Authorization": f"Bearer {cfg.api_key()}"},
            json={"model": cfg.model, "input": text, "voice": "alloy",
                  "response_format": "opus"})
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"tts http {r.status_code}")
    return r.content, "ogg"


async def _edge(text: str, voice: str) -> tuple[bytes, str]:
    import edge_tts
    out = b""
    async for ch in edge_tts.Communicate(text, voice).stream():
        if ch.get("type") == "audio":
            out += ch["data"]
    if not out:
        raise RuntimeError("edge returned no audio")
    return out, "mp3"


async def synthesize(text: str, cfg, trace=None,
                     voice: str = DEFAULT_VOICE) -> tuple[bytes, str] | None:
    """(audio bytes, extension) or None (one trace line per engine tried)."""
    text = speech_text(text)
    if not text:
        return None
    tried = engines(cfg)
    if not tried and trace:
        trace("tts_no_engine")
    for name in tried:
        try:
            if name == "keyed":
                return await _keyed(text[:CHUNK], cfg.tts)
            if name == "local":
                return await _local(text, cfg)
            return await _edge(text[:CHUNK], voice)
        except Exception as e:
            if trace:
                trace("tts_failed", engine=name,
                      error=f"{type(e).__name__}: {e}"[:160])
    return None
