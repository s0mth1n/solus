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
     the owner configured cfg.tts (a key he already holds). It is planned
     when no other installed engine can speak the language of the reply:
     nothing here knows its languages, so it is never refused for one. It is
     not planned ahead of a local or edge voice that can already speak.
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
import unicodedata
import wave

DEFAULT_VOICE = "en-IN-NeerjaNeural"   # the edge-tts voice, kept as before
CHUNK = 2000
SHORT = 300          # at or under this a reply is spoken whole
ONE_LINER = 220      # a short spoken gist, kept for callers that want one
SPOKEN_MAX = 1200    # a spoken reply is cut here, at a sentence end
# A long reply is spoken in pieces of about this size, sent as they are made
# (#151, row 73): the first note reaches him while the rest is still being
# synthesized, instead of after the whole reply has been. It is the same size
# SHORT gives "spoken whole", so a reply that fits in one piece is one note.
SPEECH_CHUNK = SHORT
MAX_NOTES = 6        # pieces spoken before the rest of the words go as text
# Both are DEFAULTS, not decisions: config.speech_chunk_chars and
# config.speech_max_notes are his to set, and 0 notes means no limit.


def chunk_chars(cfg) -> int:
    """Characters per spoken piece: his setting, or the default."""
    try:
        value = int(getattr(cfg, "speech_chunk_chars", SPEECH_CHUNK))
    except (TypeError, ValueError):
        return SPEECH_CHUNK
    return value if value > 0 else SPEECH_CHUNK


def max_notes(cfg) -> int:
    """Pieces spoken before the rest goes as text; 0 means every piece."""
    try:
        value = int(getattr(cfg, "speech_max_notes", MAX_NOTES))
    except (TypeError, ValueError):
        return MAX_NOTES
    return value if value >= 0 else MAX_NOTES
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

# Which installed engine can speak which language, and with which voice.
# The local voice is an English model: reading a Hinglish reply in it is the
# thing that makes the note feel foreign, so it is not used for one. edge-tts
# has an Indian English voice (which reads romanized Hindi the way he says it)
# and a Hindi one for Devanagari.
LANG_NAMES = {"en": "English", "hinglish": "Hinglish", "hi": "Hindi"}
LANG_VOICES = {
    "en": {"edge": "en-IN-NeerjaNeural", "edge_male": "en-IN-PrabhatNeural"},
    "hinglish": {"edge": "en-IN-NeerjaNeural",
                 "edge_male": "en-IN-PrabhatNeural"},
    "hi": {"edge": "hi-IN-SwaraNeural", "edge_male": "hi-IN-MadhurNeural"},
}
DEVANAGARI = re.compile("[\u0900-\u097F]")
# romanized Hindi words that an English sentence does not carry
_HINGLISH = re.compile(
    r"(?i)\b(hai|hain|nahi|nahin|haan|kya|kyun|kaise|kab|karna|karo|kar|"
    r"kal|aaj|abhi|phir|baje|bhej|bata|batana|theek|thik|accha|acha|mera|"
    r"meri|mujhe|tum|aap|yaar|bhai|chahiye|samajh|dena|dedo|de|raha|rahi|"
    r"gaya|gayi|kuch|bahut|matlab|bhi|hoga|hogi|chalega|chalta)\b")
_ASK_SPEED = re.compile(r"(?i)\b(slower|slow down|dheere|dheere se|"
                        r"faster|speed up|jaldi)\b")
_ASK_MALE = re.compile(r"(?i)\b(male voice|man'?s voice|a man|male|"
                       r"purush|aadmi ki awaaz)\b")
_ASK_FEMALE = re.compile(r"(?i)\b(female voice|woman'?s voice|a woman|"
                         r"female|aurat ki awaaz)\b")


def detect_language(text: str) -> str:
    """The language of a note or a reply: hi, hinglish or en."""
    t = text or ""
    if DEVANAGARI.search(t):
        return "hi"
    hits = {m.group(0).lower() for m in _HINGLISH.finditer(t)}
    return "hinglish" if len(hits) >= 2 else "en"


def asks_for(text: str) -> dict:
    """A voice he asked for by name: {'gender': 'male'|'female', 'speed': x}.

    Read from his own words, so a turn cannot invent a preference.
    """
    t = text or ""
    want = {}
    if _ASK_MALE.search(t):
        want["gender"] = "male"
    elif _ASK_FEMALE.search(t):
        want["gender"] = "female"
    if _ASK_SPEED.search(t):
        want["speed"] = 0.8 if re.search(r"(?i)slower|slow down|dheere", t) \
            else 1.2
    return want


_MATTERS_NUM = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,3}(?:,\d{3})+\b"
    r"|(?:\u20b9|Rs\.?|\$)\s?\d|\b\d+\s?(?:rupees?|lakh|crore)\b")
# a name is a capital inside a sentence, not the word a sentence opens with
_MATTERS_NAME = re.compile(r"[A-Z][a-z]{2,}")


def has_words_that_matter(text: str) -> bool:
    """A number, an amount or a name: the words a spoken summary may not
    drop, so a reply carrying one is spoken whole instead of as a gist."""
    t = text or ""
    if _MATTERS_NUM.search(t):
        return True
    for sentence in re.split(r"(?<=[.!?])\s+", t):
        if _MATTERS_NAME.search(sentence[1:]):
            return True
    return False


def voice_plan(cfg, language: str = "en", want: dict | None = None) -> dict:
    """{'engine', 'voice', 'speed'} for this language, or {'why': reason}.

    The language decides the engine, so an English note still gets the local
    voice while a Hinglish one gets the Indian English one - no global
    setting that breaks the other case. An engine that cannot do what he
    asked says so instead of doing something else.

    The order is: the local voice for English, then edge, then his own keyed
    endpoint, then a reason. The keyed endpoint comes last because a local or
    edge voice is a known voice for a known language, while its languages are
    unknown to us - but it does come, so a host that has only that endpoint
    can speak (12-17).
    """
    want = dict(want or {})
    lang = language if language in LANG_VOICES else "en"
    have = engines(cfg)
    speed = float(want.get("speed") or 0)
    gender = want.get("gender") or ""
    if lang == "en" and "local" in have and not gender:
        return {"engine": "local", "voice": "", "speed": speed or 1.0}
    if "edge" in have:
        voices = LANG_VOICES[lang]
        key = "edge_male" if gender == "male" else "edge"
        return {"engine": "edge", "voice": voices.get(key) or voices["edge"],
                "speed": speed or 1.0}
    if "keyed" in have:
        # HIS OWN ENDPOINT, PLANNED AT LAST (12-17). A host configured with
        # only cfg.tts used to fall through every branch above and be told
        # "No speech engine is set up on this host", while engines() named
        # keyed and engine() returned it - so the speak tool was offered and
        # synthesize returned None. Nothing here knows that endpoint's
        # languages, so it is not refused for one; it takes no voice and no
        # speed (one voice, its own pace), so a gender he asked for is
        # refused rather than faked.
        if gender:
            return {"why": "The voice installed here has one style, so I "
                           "cannot give you a different one. Text it is."}
        return {"engine": "keyed", "voice": "", "speed": speed or 1.0}
    if lang != "en":
        return {"why": f"No installed voice can speak {LANG_NAMES[lang]}: the "
                       "local voice is English only. Here it is in text."}
    if gender:
        return {"why": "The voice installed here has one style, so I cannot "
                       "give you a different one. Text it is."}
    return {"why": "No speech engine is set up on this host, so replies stay "
                   "text."}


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


async def _local(text: str, cfg, speed: float = 0.0) -> tuple[bytes, str]:
    folder = local_dir(cfg)
    tts = await asyncio.to_thread(_load, folder)
    sid = int(getattr(cfg, "voice_style", 0) or 0)
    speed = float(speed or getattr(cfg, "voice_speed", 1.0) or 1.0)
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
    """The engine a reply would use, or None when none is available.

    THE PLAN'S ANSWER, NOT engines()[0] (12-17): engines() lists every
    engine that could speak, best first, while voice_plan decides which one
    a reply actually uses - for English it prefers the local voice over a
    configured endpoint. Returning engines()[0] named an engine the reply
    would not use, and on a host with more than one engine it disagreed with
    the plan about which voice he would hear.
    """
    return voice_plan(cfg, "en").get("engine")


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
    """Code, tables and link dumps are read, not listened to.

    A Devanagari vowel sign is a combining mark, not a letter, so counting
    only isalpha() called every Hindi sentence unreadable and quietly kept it
    text (measured on a Hindi reply, 2026-12-16).
    """
    t = text or ""
    if "```" in t or t.count("http") > 1 or t.count("|") > 6:
        return False
    letters = sum(1 for c in t if c.isalpha()
                  or unicodedata.category(c) in ("Mn", "Mc"))
    return letters >= 0.5 * max(len(t), 1)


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


_URL_RX = re.compile(r"https?://|www\.", re.I)


def needs_text(text: str, has_file: bool = False) -> bool:
    """True when the reply carries something a listener would lose.

    A link cannot be heard, and a number or an amount read out is not
    something he can copy or check, so those keep the written text beside the
    voice note. A file arrives as itself, so it does not need the text too.
    """
    t = text or ""
    return bool(has_file or _URL_RX.search(t) or has_words_that_matter(t))


# A one-line acknowledgement: short, opens with the word that carries no
# answer, and holds nothing he would have to write down. Saying "done" out
# loud costs more attention than it saves, so it stays written even when the
# note came in as speech (12-18).
_ACK_OPEN = re.compile(
    r"(?i)^(?:ok(?:ay)?|done|got it|sure|noted|will do|on it|booked|sent|set|"
    r"saved|received|alright|cool|perfect|yes|no|thanks|thank you)\b")
_ACK_MAX = 80


def is_ack(text: str) -> bool:
    """True for a bare acknowledgement: "Done, it is booked." not "Booked for
    7:40 pm at the clinic on FC Road." The digit and the length are what keep
    a real answer from being read as an ack - an ack never carries a time, a
    price or a name, because that is the part he needs to see."""
    t = " ".join((text or "").split())
    if not t or len(t) > _ACK_MAX or not _ACK_OPEN.match(t) or re.search(r"\d", t):
        return False
    # a name inside the sentence makes it an answer, not an ack: "Done -
    # Suresh confirmed it" is something he may need to read
    return not re.search(r"[A-Z][a-z]{2,}", t[1:])


# Something he has to copy: a link, or a code with both letters and digits in
# one token (an OTP, a booking reference, a verification code). Neither can be
# heard, and a spoken "a link" beside the text is worse than the text alone.
_CODE = re.compile(r"\b(?=[A-Za-z0-9-]{4,}\b)(?=[^\s]*\d)[^\s]*[A-Za-z][^\s]*")


def carries_copy(text: str) -> bool:
    t = text or ""
    return bool(_URL_RX.search(t) or _CODE.search(t))


def policy(mode: str | None, voice_in: bool, text: str,
           has_file: bool = False, is_card: bool = False) -> str:
    """What goes out for a reply. mode: None/'on' (the way he spoke),
    'off', 'always'. Returns 'text', 'voice' (spoken, nothing written) or
    'voice+text' (spoken, and the words beside it because they carry a link,
    a number or a file).

    A typed message never gets a voice note on its own: a spoken answer he
    did not ask for is noise. /voice always is him asking for it, so that
    still speaks.
    """
    mode = (mode or "on").lower()
    t = (text or "").strip()
    if mode == "off" or not t or not speakable(t) or not speech_text(t):
        return "text"
    if not voice_in and mode != "always":
        return "text"
    # THE THREE THINGS THAT STAY WRITTEN (main, 12-18): a card is read, not
    # heard; a link or a code cannot be heard and cannot be copied from a
    # voice note; and a one-line ack is cheaper to read than to listen to.
    # Everything else is spoken, in the words the text would have had.
    if is_card or carries_copy(t) or is_ack(t):
        return "text"
    return "voice+text" if needs_text(t, has_file) else "voice"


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


async def _edge(text: str, voice: str,
                speed: float = 1.0) -> tuple[bytes, str]:
    import edge_tts
    rate = f"{int(round((speed - 1.0) * 100)):+d}%"
    out = b""
    async for ch in edge_tts.Communicate(text, voice, rate=rate).stream():
        if ch.get("type") == "audio":
            out += ch["data"]
    if not out:
        raise RuntimeError("edge returned no audio")
    # edge hands back mp3; a voice note is ogg/opus, so it is transcoded when
    # an encoder is here and sent as mp3 (which Telegram also plays as a
    # voice note) when one is not
    try:
        return to_opus(out), "ogg"
    except Exception:
        return out, "mp3"


async def synthesize(text: str, cfg, trace=None,
                     voice: str = DEFAULT_VOICE, language: str = "",
                     want: dict | None = None) -> tuple[bytes, str] | None:
    """(audio bytes, extension) or None, with one trace line per reason.

    The language picks the voice (voice_plan), so a Hinglish reply is not read
    out in an English accent and an English one still gets the local voice.
    A language nothing installed can speak returns None: the reply goes out
    as text rather than in the wrong voice.
    """
    text = speech_text(text)
    if not text:
        return None
    lang = language or detect_language(text)
    plan = voice_plan(cfg, lang, want)
    if "why" in plan:
        if trace:
            trace("tts_no_voice", language=lang, why=plan["why"][:120])
        return None
    name = plan["engine"]
    speed = float(plan.get("speed") or 1.0)
    try:
        if name == "local":
            return await _local(text, cfg, speed)
        if name == "edge":
            return await _edge(text[:CHUNK], plan["voice"] or voice, speed)
        # the owner's own endpoint: nothing here knows its languages
        return await _keyed(text[:CHUNK], cfg.tts)
    except Exception as e:
        if trace:
            trace("tts_failed", engine=name,
                  error=f"{type(e).__name__}: {e}"[:160])
        for other in engines(cfg):
            if other == name:
                continue
            try:
                if other == "edge":
                    alt = voice_plan(cfg, "en")
                    if "why" not in alt:
                        return await _edge(text[:CHUNK],
                                           alt.get("voice") or voice, speed)
                if other == "keyed" and getattr(cfg, "tts", None):
                    return await _keyed(text[:CHUNK], cfg.tts)
            except Exception:
                continue
        return None
