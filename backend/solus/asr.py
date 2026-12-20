"""Speech-to-text for voice notes (ported from nanobot, MIT).

Source: HKUDS/nanobot at main (read 2026-12-16), files
``nanobot/audio/transcription.py``, ``nanobot/audio/transcription_registry.py``
and ``nanobot/providers/transcription.py``. MIT, Copyright (c) 2025-present
Xubin Ren and the nanobot contributors; see NOTICE and PROVENANCE.md.

Kept from the source, because these are the parts that are proven there:
  - a provider registry whose default is Groq's free ``whisper-large-v3``,
    with the OpenAI-compatible ``/audio/transcriptions`` call the rest share;
  - the retry policy: three retries, 1/2/4s backoff, only on 408/429/5xx and
    on connect/read/write/timeout errors, never on another 4xx (a bad key is
    not retried, it only burns quota);
  - the audio mime/format table, so an ``.oga``/``.opus`` voice note is
    uploaded as ``audio/ogg`` and not as ``application/octet-stream``;
  - the upload size cap, checked before anything leaves the box;
  - "no transcript" is an empty string plus a reason, never an exception the
    caller has to guess at.

Adapted to Solus: one owner and a sync config object instead of a pydantic
config tree, plain reasons instead of a WebUI error taxonomy, a duration cap
that suits a chat channel (nanobot's 120s is a WebUI upload limit; a voice
note to a friend is longer), and the provider is resolved from the keys he
already has so voice notes work without new configuration.
"""
from __future__ import annotations

import glob
import io
import os
import re
from dataclasses import dataclass

DEFAULT_MAX_MB = 25          # Groq's free upload ceiling, the smallest of the set
DEFAULT_MAX_SECONDS = 900    # 15 minutes of speech; longer is refused, not silently cut
RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504})
BACKOFF = (1.0, 2.0, 4.0)    # 3 retries, 4 attempts total (nanobot's constants)

# name -> (default base_url, default model). The model names are the ones the
# source ships as defaults for each provider.
PROVIDERS = {
    "groq": ("https://api.groq.com/openai/v1", "whisper-large-v3"),
    "openai": ("https://api.openai.com/v1", "whisper-1"),
    "openrouter": ("https://openrouter.ai/api/v1", "openai/whisper-1"),
    "nvidia": ("https://integrate.api.nvidia.com/v1",
               "nvidia/parakeet-ctc-1.1b-asr"),
}
_HOSTS = (("groq.com", "groq"), ("openai.com", "openai"),
          ("openrouter.ai", "openrouter"), ("nvidia.com", "nvidia"))

_MIME = {".m4a": "audio/mp4", ".mpga": "audio/mpeg", ".ogg": "audio/ogg",
         ".oga": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav",
         ".weba": "audio/webm", ".webm": "audio/webm", ".mp3": "audio/mpeg",
         ".flac": "audio/flac", ".aac": "audio/aac", ".mp4": "audio/mp4"}
_FORMAT = {"oga": "ogg", "opus": "ogg", "mpga": "mp3", "mpeg": "mp3",
           "mp4": "m4a", "weba": "webm"}

# The reason a transcript is missing, as the words he reads. A missing
# transcript is never silence and never a stack trace.
PLAIN = {
    "no_key": "Voice notes need a speech-to-text key and none is set up yet.",
    "too_big": "That voice note is too big to transcribe. Type the gist?",
    "too_long": "That voice note is too long to transcribe. Type the gist?",
    "bad_format": "I can't read that audio format. Type it for me?",
    "auth": "The speech-to-text key was rejected, so I could not hear that. "
            "Type it for me?",
    "rate": "The speech service is rate-limited right now. Try again in a "
            "minute, or type it?",
    "unavailable": "The speech service did not answer. Try again, or type it?",
    # the service answered and refused the audio itself (400/413/415/422).
    # Reporting that as "did not answer" is wrong twice over: it hides that
    # the note never had a chance, and it invites him to resend the same file
    "rejected": "That voice note is one the speech service would not take, "
                "so the problem is the audio and not you. Send it again as a "
                "new recording, or type it?",
    "empty": "Got nothing from that voice note. Type it?",
    # our side broke reading it, so the words never blame the note
    "read_failed": "Something broke while I was reading that voice note, so "
                   "I did not hear it. Type it for me?",
    "no_speech": "That note had no words I could make out. Type it, or send "
                 "it again?",
    # the offline engine: nothing left the box, so the note is not lost, but
    # this host cannot hear it yet. Both reasons name the one missing piece
    "no_local_model": "I have no voice model on this box to hear that with. "
                      "Type it, or send it when the model is installed?",
    "no_ffmpeg": "This box has no audio decoder, so I could not open that "
                 "note. Type it for me?",
}


# Whisper's own language detection is what mangles a Hinglish note: told
# nothing, it picks English and writes "Cal sham co panch bahasuresh co phone
# conai" for "kal shaam ko paanch baje Suresh ko phone karna hai" (measured
# 2026-12-16 on tests/fixtures/voice). A short mixed-language prompt fixes it
# without forcing a language - forcing `language=hi` on the same clip turned
# the Hindi into mangled Devanagari, which is worse, and it would break a
# plain English note on the same chat.
def hinglish_vocab() -> list:
    """The candidate vocabulary, one word or phrase per line, comments
    skipped. A fixed file, so a test can hold it against every fixture's
    truth: a hint that lists the words of the sentence being transcribed is
    the answer handed to the transcriber."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "asr_hinglish_vocab.txt")
    try:
        with open(path, encoding="utf-8") as f:
            return [ln.strip() for ln in f
                    if ln.strip() and not ln.strip().startswith("#")]
    except OSError:
        return []


def hinglish_vocab_text() -> str:
    return " ".join(hinglish_vocab())


def candidate_hint() -> str:
    """The hint a vocabulary would build, kept out of PROMPT_HINGLISH until
    an unseen recording says whether it generalises."""
    vocab = hinglish_vocab()
    return ("Hinglish: Hindi and English mixed. Common words: "
            + ", ".join(vocab)
            + ". Keep names, times and numbers exactly as said.")


PROMPT_HINGLISH = (
    # The example carries no word from any fixture truth: it used to read
    # "mera naam Suresh hai, kal milte hain", which put a name and a word
    # from the audio into the hint (docs/ASR-ACCENT.md, the leak test). A
    # hint that lists the answer is not a hint.
    "Hinglish voice note: Hindi words written in English letters, mixed with "
    "English words. Example: aaj office jaana, thoda late.")

# Whisper's filler on audio it cannot read: it answers with boilerplate
# instead of nothing, and acting on "thank you for watching" is inventing.
BOILERPLATE = (
    "thank you for watching", "thanks for watching", "please subscribe",
    "subtitles by", "amara.org", "subscribe to my channel",
    "transcription by", "www.", ".com",
)

_TIME = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s?(?:am|pm)\b"
                   r"|\b\d{1,2}\s?(?:baje|bajkar)\b", re.I)
_MONEY = re.compile(r"(?:rs\.?|inr|\u20b9|\$)\s?\d[\d,]*|\b\d[\d,]*\s?"
                    r"(?:rupees?|rupaye|crore|lakh|thousand|hundred)\b", re.I)
_NAME = re.compile(r"\b[A-Z][a-z]{2,}\b")
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_STOP_NAME = frozenset("the and for with that this from have will your you "
                       "what when where which remind call send tomorrow today "
                       "please done yes but not".split())


def words_that_matter(text: str) -> list[str]:
    """The tokens a misheard note gets wrong: a time, an amount, a name.

    Empty means nothing in the transcript can be misread into the wrong
    action, so the note can be answered without showing it back.
    """
    t = text or ""
    out = []
    for rx in (_TIME, _MONEY):
        out.extend(m.group(0).strip() for m in rx.finditer(t))
    for m in _NAME.finditer(t):
        w = m.group(0)
        if w.lower() not in _STOP_NAME:
            out.append(w)
    if _DEVANAGARI.search(t):
        out.append("hindi")
    seen, uniq = set(), []
    for w in out:
        k = w.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(w)
    return uniq


def looks_like_noise(text: str) -> bool:
    """A transcript with no words in it, or whisper's own filler."""
    t = (text or "").strip()
    if not t:
        return True
    low = t.lower()
    if any(b in low for b in BOILERPLATE) and len(low) < 120:
        return True
    if re.fullmatch(r"[\[\(][^\]\)]*[\]\)][\s.!?]*", t):
        return True        # "[Music]", "(applause)": a marker, not words
    stripped = re.sub(r"[\[\]()\u266a\u266b\s.,!?\-]+", "", t)
    return not stripped or not re.search(r"[^\W\d_]", stripped, re.U)


# ---------------------------------------- what the model disowned
#
# A transcript is not a promise that every word in it was said. Whisper
# writes a sentence on audio it could not read, and the tail of a long note
# is where it happens: every split run on the 270 s note in docs/LONG-VOICE.md
# ended with the same sentence nobody said, character for character. Asked for
# verbose_json, the model publishes its own doubt segment by segment -
# no_speech_prob and avg_logprob - and whisper itself drops a segment that has
# both (whisper/transcribe.py: skip when no_speech_prob > no_speech_threshold
# and avg_logprob < logprob_threshold, defaults 0.6 and -1.0). Solus asks for
# those numbers where the endpoint publishes them and applies the same rule,
# so an invented tail does not reach the turn as his words.
NO_SPEECH_MAX = 0.6      # whisper's no_speech_threshold
LOGPROB_MIN = -1.0       # whisper's logprob_threshold
# The endpoints that answer with per-segment numbers. Anything else is asked
# for plain text: a response format an endpoint does not know is a 400, and a
# 400 on this path costs the whole note.
VERBOSE_PROVIDERS = frozenset({"groq", "openai"})


def disowned(seg: dict) -> bool:
    """Whether the model disowned this segment: whisper's own rule.

    Both numbers have to say so. A confident passage the model thought was
    quiet is still his, and an unsure one it thought was speech is a word it
    half heard - neither is an invention, and dropping either loses words he
    said. A segment with no numbers is kept: nothing to judge it by.
    """
    try:
        no_speech = float(seg.get("no_speech_prob"))
        logprob = float(seg.get("avg_logprob"))
    except (TypeError, ValueError):
        return False
    return no_speech > NO_SPEECH_MAX and logprob < LOGPROB_MIN


def _segments_of(body: bytes) -> list:
    """The per-segment records a verbose_json answer carries, or [] when the
    answer is plain text or the endpoint ignored the format."""
    import json
    try:
        payload = json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    segments = payload.get("segments")
    return segments if isinstance(segments, list) else []


def _heard_of(segments: list, whole: str = "") -> tuple[str, str | None, int]:
    """(text, reason, dropped) from segments, without the disowned ones."""
    kept, dropped, seen = [], 0, 0
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        said = " ".join(str(seg.get("text") or "").split())
        if not said:
            continue
        seen += 1
        if disowned(seg):
            dropped += 1
            continue
        kept.append(said)
    if not seen:
        # a segments list with no words in it is not a transcript either: fall
        # back to the answer's own text rather than deciding the note was empty
        said = " ".join((whole or "").split())
        return said, (None if said else "empty"), 0
    if not kept:
        return "", "no_speech", dropped
    return " ".join(kept), None, dropped


class AsrError(Exception):
    """A transcription attempt that produced no text, with its reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Asr:
    """One resolved transcription plan: where, with which key, which model.

    ``engine`` says which way the audio is read: ``http`` uploads it to an
    OpenAI-compatible endpoint, ``local`` decodes it on this box with
    sherpa-onnx and never touches the network (see LOCAL_* below).
    """
    provider: str
    base_url: str
    model: str
    key: str
    language: str = ""
    prompt: str = ""
    max_mb: int = DEFAULT_MAX_MB
    max_seconds: int = DEFAULT_MAX_SECONDS
    engine: str = "http"
    local_dir: str = ""

    @property
    def configured(self) -> bool:
        if self.engine == "local":
            return bool(self.local_dir)
        return bool(self.key and self.base_url and self.model)

    @property
    def endpoint(self) -> str:
        base = (self.base_url or "").rstrip("/")
        if base.endswith("/audio/transcriptions"):
            return base          # already a complete endpoint
        return base + "/audio/transcriptions"

    @property
    def verbose(self) -> bool:
        """Whether to ask for per-segment numbers (see NO_SPEECH_MAX): only
        a whisper model on an endpoint that publishes them."""
        return (self.engine == "http" and self.provider in VERBOSE_PROVIDERS
                and "whisper" in (self.model or "").lower())


def _prompt_for(model: str, cfg) -> str:
    """The hint sent with the upload. Whisper's language detection is what
    mangles a Hinglish note, so a whisper model gets the built-in hint unless
    the owner set his own ("none" turns it off). Another model is sent only
    what he configured: an unknown field can be a 400 on a strict endpoint."""
    set_prompt = str(getattr(cfg, "asr_prompt", "") or "").strip()
    if set_prompt:
        return "" if set_prompt.lower() == "none" else set_prompt
    return PROMPT_HINGLISH if "whisper" in (model or "").lower() else ""


def _provider_for(base_url: str, name: str = "") -> str:
    n = (name or "").strip().lower()
    if n in PROVIDERS:
        return n
    host = (base_url or "").lower()
    for needle, prov in _HOSTS:
        if needle in host:
            return prov
    return ""


def _key_for(cfg, name: str) -> str:
    """The key for a provider name, from the providers he configured."""
    for p in getattr(cfg, "providers", ()) or ():
        if str(getattr(p, "name", "")).split("-k")[0].lower() != name:
            continue
        key = p.api_key() if hasattr(p, "api_key") else ""
        if key:
            return key
    env = {"groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY",
           "openrouter": "OPENROUTER_API_KEY", "nvidia": "NVIDIA_API_KEY"}
    return os.environ.get(env.get(name, ""), "")


def resolve(cfg) -> Asr | None:
    """The plan for this box, or None when it cannot transcribe at all.

    ``asr_engine`` decides the way in: ``local`` reads the note on this box,
    ``http`` uploads it, and empty (the default) keeps the behaviour the
    comparison named - a Groq key he already holds transcribes with Groq's
    free whisper model, and the local engine is used only when there is no
    key to upload with and the model is installed. So a box with a key and a
    model still sends the note to the free endpoint, which is what reads his
    accented Hinglish best; a box with neither is deaf and says so.
    """
    engine = str(getattr(cfg, "asr_engine", "") or "").strip().lower()
    if engine == "local" or (not engine and not _key_for(cfg, "groq")
                              and not getattr(cfg, "asr", None)
                              and local_ready(cfg)):
        plan = _local_plan(cfg)
        if plan is not None:
            return plan
        if engine == "local":
            return None            # asked for local: never silently upload
    explicit = getattr(cfg, "asr", None)
    if explicit is not None:
        base = str(getattr(explicit, "base_url", "") or "")
        name = _provider_for(base, getattr(explicit, "name", ""))
        model = str(getattr(explicit, "model", "") or "")
        if not name and not base and not model:
            # `asr:` with only a key env: Groq's free whisper is the default,
            # the same default the source ships
            name = "groq"
        if not model and name:
            model = PROVIDERS[name][1]
        if not base and name:
            base = PROVIDERS[name][0]
        key = explicit.api_key() if hasattr(explicit, "api_key") else ""
        plan = Asr(provider=name or "custom", base_url=base, model=model,
                   key=key,
                   language=str(getattr(cfg, "asr_language", "") or ""),
                   prompt=_prompt_for(model, cfg),
                   max_mb=int(getattr(cfg, "voice_max_mb", DEFAULT_MAX_MB)),
                   max_seconds=int(getattr(cfg, "voice_max_seconds",
                                          DEFAULT_MAX_SECONDS)))
        return plan if plan.configured else None
    key = _key_for(cfg, "groq")
    if not key:
        return None
    base, model = PROVIDERS["groq"]
    # the built-in Hinglish prompt only on the default path: an explicit
    # `asr:` block is the owner saying what his endpoint should be sent
    return Asr(provider="groq", base_url=base, model=model, key=key,
               language=str(getattr(cfg, "asr_language", "") or ""),
               prompt=_prompt_for(model, cfg),
               max_mb=int(getattr(cfg, "voice_max_mb", DEFAULT_MAX_MB)),
               max_seconds=int(getattr(cfg, "voice_max_seconds",
                                      DEFAULT_MAX_SECONDS)))


def mime_for(filename: str, given: str = "") -> str:
    if given:
        return given
    ext = os.path.splitext(filename or "")[1].lower()
    return _MIME.get(ext, "audio/ogg")


def format_for(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lstrip(".").lower()
    return _FORMAT.get(ext, ext or "ogg")


def ext_for(mime: str = "", filename: str = "") -> str:
    """The upload extension for a note, from its filename or its mime type
    (Telegram hands us `audio/ogg`, not a name)."""
    ext = os.path.splitext(filename or "")[1].lstrip(".").lower()
    if ext:
        return _FORMAT.get(ext, ext)
    m = (mime or "").lower()
    for needle, e in (("ogg", "ogg"), ("opus", "ogg"), ("mpeg", "mp3"),
                      ("m4a", "m4a"), ("mp4", "m4a"), ("wav", "wav"),
                      ("webm", "webm"), ("flac", "flac"), ("aac", "aac")):
        if needle in m:
            return e
    return "ogg"


async def _post(url: str, headers: dict, filename: str, blob: bytes,
                mime: str, model: str, language: str = "",
                prompt: str = "", response_format: str = "") -> tuple[int, bytes]:
    """One multipart upload. Module-level so a test can stand in for it."""
    import httpx
    fields = {"model": model}
    if language:
        fields["language"] = language
    if prompt:
        fields["prompt"] = prompt
    if response_format:
        fields["response_format"] = response_format
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(url, headers=headers,
                         files={"file": (filename, blob, mime)},
                         data=fields)
    return r.status_code, r.content


def _text_of(body: bytes) -> tuple[str, str | None]:
    import json
    try:
        payload = json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return "", "malformed"
    if not isinstance(payload, dict):
        return "", "malformed"
    text = payload.get("text")
    if not isinstance(text, str):
        return "", "malformed"
    return text.strip(), (None if text.strip() else "empty")


# ------------------------------------------------------------ local engine
#
# A note read on this box: ffmpeg decodes the ogg/opus to 16 kHz mono and
# sherpa-onnx (Apache-2.0, k2-fsa/sherpa-onnx) runs a whisper model (the
# weights are MIT, openai/whisper). Nothing leaves the host and no key is
# needed, which is the point: a box with no network still hears a note.
#
# The footprint is why this is not the default. Measured on a 1-core box
# (2026-12-18): whisper tiny.en int8 is 103 MB on disk, 260 MB peak RSS, and
# 0.25 s to read 5 s of speech. On the half-core box that is about half a
# second a note, and 260 MB is half of the 512 MB it has - so one model at a
# time, loaded in a thread, and the free endpoint is preferred while a key
# exists (docs/ASR-LOCAL.md).
LOCAL_FILES = (
    ("encoder", ("*-encoder.int8.onnx", "*-encoder.onnx")),
    ("decoder", ("*-decoder.int8.onnx", "*-decoder.onnx")),
    ("tokens", ("*-tokens.txt",)),
)
LOCAL_SAMPLE_RATE = 16000
_LOCAL_CACHE: dict = {}


def local_dir(cfg) -> str:
    """Where the local model lives: asr_local_dir, else <data>/asr."""
    set_dir = str(getattr(cfg, "asr_local_dir", "") or "").strip()
    if set_dir:
        return set_dir
    data = str(getattr(cfg, "data_dir", "") or "").strip()
    return os.path.join(data, "asr") if data else ""


def local_files(folder: str) -> dict | None:
    """The model's files as {field: path}, or None if any is missing."""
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
    """True when a model folder is complete and sherpa-onnx is importable."""
    if local_files(local_dir(cfg)) is None:
        return False
    try:
        import sherpa_onnx  # noqa: F401
    except Exception:
        return False
    return True


def _local_plan(cfg) -> Asr | None:
    if not local_ready(cfg):
        return None
    return Asr(provider="local", base_url="", model="whisper", key="",
               language=str(getattr(cfg, "asr_language", "") or ""),
               max_mb=int(getattr(cfg, "voice_max_mb", DEFAULT_MAX_MB)),
               max_seconds=int(getattr(cfg, "voice_max_seconds",
                                      DEFAULT_MAX_SECONDS)),
               engine="local", local_dir=local_dir(cfg))


def _recognizer(folder: str):
    """The loaded recogniser for this folder, built once and kept.

    ``language`` is empty for a multilingual model, so whisper detects the
    language the way the cloud path does (forcing English is what mangles a
    Hinglish note); an English-only model is told so, because it has no
    other language to choose.
    """
    rec = _LOCAL_CACHE.get(folder)
    if rec is not None:
        return rec
    import sherpa_onnx
    files = local_files(folder)
    if files is None:
        raise RuntimeError("no voice model in " + folder)
    english_only = any(".en-" in os.path.basename(p) for p in files.values())
    rec = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=files["encoder"], decoder=files["decoder"],
        tokens=files["tokens"],
        language="en" if english_only else "",
        task="transcribe", num_threads=1)
    _LOCAL_CACHE[folder] = rec
    return rec


def decode_to_wav(data: bytes, rate: int = LOCAL_SAMPLE_RATE) -> bytes:
    """Any audio -> 16 kHz mono 16-bit WAV, through ffmpeg. A Telegram voice
    note is ogg/opus, which is why this is a decoder and not a wav reader."""
    import shutil
    import subprocess
    exe = shutil.which("ffmpeg")
    if not exe:
        raise FileNotFoundError("ffmpeg")
    r = subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
         "-ac", "1", "-ar", str(rate), "-f", "wav", "pipe:1"],
        input=data, capture_output=True, timeout=60)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("ffmpeg could not decode it: "
                           + r.stderr.decode("utf-8", "replace")[:160])
    return r.stdout


def wav_samples(blob: bytes) -> list:
    """A 16-bit mono WAV as float samples in [-1, 1]."""
    import wave
    with wave.open(io.BytesIO(blob), "rb") as w:
        rate = w.getframerate()
        width = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if rate != LOCAL_SAMPLE_RATE or width != 2:
        raise RuntimeError(f"unexpected wav ({rate} Hz, {width} bytes)")
    return [int.from_bytes(raw[i:i + 2], "little", signed=True) / 32768.0
            for i in range(0, len(raw) - 1, 2)]


async def local_transcribe(data: bytes, plan: Asr, trace=None) -> tuple[str, str | None]:
    """(text, reason) from the model on this box. Never uploads anything."""
    import asyncio
    try:
        wav = await asyncio.to_thread(decode_to_wav, data)
    except FileNotFoundError:
        _trace(trace, "asr_local_no_ffmpeg")
        return "", "no_ffmpeg"
    except Exception as e:
        _trace(trace, "asr_local_decode",
               error=f"{type(e).__name__}: {e}"[:160])
        return "", "rejected"
    try:
        rec = await asyncio.to_thread(_recognizer, plan.local_dir)
        samples = wav_samples(wav)
    except Exception as e:
        _trace(trace, "asr_local_model",
               error=f"{type(e).__name__}: {e}"[:160])
        return "", "no_local_model"
    if not samples:
        return "", "empty"

    def _run():
        stream = rec.create_stream()
        stream.accept_waveform(LOCAL_SAMPLE_RATE, samples)
        rec.decode_stream(stream)
        return str(getattr(stream.result, "text", "") or "").strip()

    try:
        text = await asyncio.to_thread(_run)
    except Exception as e:
        _trace(trace, "asr_local_decode_run",
               error=f"{type(e).__name__}: {e}"[:160])
        return "", "read_failed"
    if not text or looks_like_noise(text):
        _trace(trace, "asr_local_noise", text=text[:120])
        return "", "no_speech"
    return text, None


async def transcribe(data: bytes, cfg, *, filename: str = "voice.ogg",
                     mime: str = "", seconds: int = 0,
                     trace=None) -> tuple[str, str | None]:
    """(text, reason). reason is None when there is text.

    Nothing leaves the box when the note is too big, too long or of a format
    the endpoint cannot take: the cap is checked first, exactly as the source
    does, because a failed 25 MB upload costs the whole free minute.
    """
    import asyncio
    plan = resolve(cfg)
    if plan is None:
        # a box asked for the local engine and has no model is not a box
        # with no key: saying "no key" would send him looking for the wrong
        # thing, and the model is the piece he can actually install
        if str(getattr(cfg, "asr_engine", "") or "").lower() == "local":
            return "", "no_local_model"
        return "", "no_key"
    size = len(data or b"")
    if not size:
        return "", "empty"
    if plan.max_mb and size > plan.max_mb * 1024 * 1024:
        _trace(trace, "asr_too_big", size=size, cap=plan.max_mb)
        return "", "too_big"
    if plan.max_seconds and seconds and seconds > plan.max_seconds:
        _trace(trace, "asr_too_long", seconds=seconds, cap=plan.max_seconds)
        return "", "too_long"
    fmt = format_for(filename)
    if fmt not in ("ogg", "mp3", "m4a", "wav", "webm", "flac", "aac"):
        _trace(trace, "asr_bad_format", fmt=fmt)
        return "", "bad_format"
    if plan.engine == "local":
        return await local_transcribe(data, plan, trace=trace)
    headers = {"Authorization": f"Bearer {plan.key}"}
    payload = mime_for(filename, mime)
    # ask for the per-segment numbers when the endpoint publishes them, so the
    # segment the model disowned can be dropped (see NO_SPEECH_MAX)
    verbose = "verbose_json" if plan.verbose else ""
    format_refused = False
    last = "unavailable"
    for attempt in range(len(BACKOFF) + 1):
        try:
            code, body = await _post(plan.endpoint, headers,
                                     f"voice.{fmt}", data, payload,
                                     plan.model, plan.language, plan.prompt,
                                     response_format=verbose)
        except Exception as e:      # connect/read/timeout: retry, then give up
            last = "unavailable"
            _trace(trace, "asr_transport", attempt=attempt,
                   error=f"{type(e).__name__}: {e}"[:160])
            if attempt < len(BACKOFF):
                await asyncio.sleep(BACKOFF[attempt])
                continue
            return "", last
        if code in RETRY_STATUS:
            last = "rate" if code == 429 else "unavailable"
            _trace(trace, "asr_http", attempt=attempt, code=code)
            if attempt < len(BACKOFF):
                await asyncio.sleep(BACKOFF[attempt])
                continue
            return "", last
        if code in (401, 403):
            _trace(trace, "asr_auth", code=code)
            return "", "auth"
        if code in (400, 413, 415, 422):
            if verbose and not format_refused:
                # the endpoint refused the response format, not the audio:
                # ask again the plain way rather than telling him his note was
                # rejected for a reason that is ours
                _trace(trace, "asr_verbose_refused", code=code)
                format_refused, verbose = True, ""
                continue
            # the audio was refused: too big, too long, a codec it cannot
            # decode, or nothing it could read inside. Not a service outage,
            # so it is not reported as one
            _trace(trace, "asr_rejected", code=code)
            return "", "rejected"
        if code != 200:
            _trace(trace, "asr_http", code=code)
            return "", "unavailable"
        text, why = _text_of(body)
        if verbose:
            segments = _segments_of(body)
            if segments:
                text, why, dropped = _heard_of(segments, text)
                if dropped:
                    _trace(trace, "asr_disowned", dropped=dropped,
                           kept=len(segments) - dropped)
        if not why and looks_like_noise(text):
            # whisper answers unreadable audio with boilerplate or a bracket
            # marker; passing that on acts on words he never said
            _trace(trace, "asr_noise", text=text[:120])
            return "", "no_speech"
        if why:
            _trace(trace, "asr_result", reason=why)
        return text, why
    return "", last


# ------------------------------------------------------- long notes, split
#
# Past about two minutes one upload stops arriving whole: measured on a
# 270 s Hinglish note, the transcript carried 10.6 Devanagari characters per
# second of speech up to 120 s, then 6.0/6.6/7.9 at 270 s over three runs -
# 57% to 75% of what was said, varying by run, with no sign to the reader that
# anything was missing (docs/LONG-VOICE.md). So a long note goes up in pieces
# and the answers are joined in order.
SPLIT_AFTER = 120          # seconds; above this one upload loses words
SPLIT_PIECE = 60           # seconds per piece: complete on its own, measured
_SAMPLE_RATE = 48000       # Opus granule positions are 48 kHz samples
_FRAGMENT = 4000           # bytes; about a second of speech at 32 kbps


def _ffmpeg_pieces(data: bytes, piece: int) -> list:
    """Cut with ffmpeg's segment muxer, no re-encode. [] when there is no
    ffmpeg on the host (the product already needs one to encode a spoken
    reply, so this adds no dependency it does not have)."""
    import glob
    import os
    import shutil
    import subprocess
    import tempfile
    exe = shutil.which("ffmpeg")
    if not exe:
        return []
    d = tempfile.mkdtemp(prefix="asr-split-")
    src = os.path.join(d, "in.ogg")
    try:
        with open(src, "wb") as f:
            f.write(data)
        r = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-i", src,
             "-f", "segment", "-segment_time", str(piece), "-c", "copy",
             os.path.join(d, "p%03d.ogg")],
            capture_output=True, timeout=60)
        if r.returncode != 0:
            return []
        out = []
        for path in sorted(glob.glob(os.path.join(d, "p*.ogg"))):
            with open(path, "rb") as f:
                blob = f.read()
            if blob[:4] == b"OggS" and len(blob) > 200:
                out.append(blob)
        # the segmenter can end with a stub of a few dozen bytes: a fragment
        # with no speech in it, and its own upload that the model fills in
        while len(out) > 1 and len(out[-1]) < _FRAGMENT:
            out.pop()
        return out if len(out) > 1 else []
    except Exception:
        return []
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _ogg_pages(data: bytes) -> list:
    """(start, end, granule) for every Ogg page: a page is 27 header bytes,
    a segment count, that many segment lengths, then the payload."""
    pages, i, n = [], 0, len(data)
    while i + 27 <= n and data[i:i + 4] == b"OggS":
        segs = data[i + 26]
        if i + 27 + segs > n:
            break
        size = 27 + segs + sum(data[i + 27:i + 27 + segs])
        granule = int.from_bytes(data[i + 6:i + 14], "little", signed=False)
        if i + size > n:
            break
        pages.append((i, i + size, granule))
        i += size
    return pages


def _page_pieces(data: bytes, piece: int) -> list:
    """Cut at page boundaries in pure Python, for a host with no ffmpeg.
    Every piece repeats the stream headers (the pages before the first one
    that carries audio), so each is a stream the endpoint can decode."""
    pages = _ogg_pages(data)
    if len(pages) < 4:
        return []
    head_end = 0
    for start, end, granule in pages:
        if granule:
            break
        head_end = end
    headers = data[:head_end]
    audio = [p for p in pages if p[0] >= head_end]
    if len(audio) < 2:
        return []
    step = piece * _SAMPLE_RATE
    out, cur, boundary = [], [], audio[0][2] + step
    for start, end, granule in audio:
        cur.append((start, end))
        if granule >= boundary:
            out.append(headers + b"".join(data[a:b] for a, b in cur))
            cur = []
            boundary += step
    if cur:
        out.append(headers + b"".join(data[a:b] for a, b in cur))
    while len(out) > 1 and len(out[-1]) < _FRAGMENT:
        out.pop()          # a stub with no speech in it, not a piece
    return out if len(out) > 1 else []


def split_ogg(data: bytes, piece: int = SPLIT_PIECE) -> list:
    """The note in pieces of about `piece` seconds, in order. [data] when it
    cannot be cut, so a caller never loses the note to a splitter."""
    pieces = _ffmpeg_pieces(data, piece) or _page_pieces(data, piece)
    return pieces or [data]


def join_seams(parts: list) -> str:
    """The pieces as one transcript, in order, without saying the words at a
    cut twice. A cut lands inside a sentence, so the end of one piece and the
    start of the next often repeat a word or three; only a run that appears
    at both sides of the seam is dropped, never a word said once."""
    out = ""
    for part in parts:
        part = " ".join((part or "").split())
        if not part:
            continue
        if not out:
            out = part
            continue
        a, b = out.split(), part.split()
        overlap = 0
        # two words or more: a single repeated word is far more often the
        # same word said twice than a seam, and dropping it would lose one
        for k in range(min(6, len(a), len(b)), 1, -1):
            if [w.lower() for w in a[-k:]] == [w.lower() for w in b[:k]]:
                overlap = k
                break
        out = " ".join(a + b[overlap:])
    return out


async def transcribe_note(data: bytes, cfg, *, filename: str = "voice.ogg",
                          mime: str = "", seconds: int = 0, trace=None,
                          piece: int = SPLIT_PIECE,
                          after: int = SPLIT_AFTER):
    """(text, reason, info) for a voice note, splitting a long one.

    info is {"split": bool, "pieces": n, "heard": k}: a caller can say how
    much of the note was read instead of presenting a partial as the whole
    thing. A piece that fails does not throw away the pieces that worked.
    """
    if not seconds or seconds <= after:
        text, why = await transcribe(data, cfg, filename=filename, mime=mime,
                                     seconds=seconds, trace=trace)
        return text, why, {"split": False, "pieces": 1, "heard": 1 if text
                           else 0}
    # pieces of equal length rather than full ones and a short tail: a
    # tail of a few seconds is its own upload, and a short last piece is
    # where the model fills in words nobody said
    import math
    n = max(2, math.ceil(seconds / piece))
    each = math.ceil(seconds / n)
    parts = split_ogg(data, each)
    if len(parts) < 2:
        # A LONG NOTE THAT COULD NOT BE CUT IS STILL A LONG NOTE: one upload
        # of 270 s was measured carrying 57-75% of the words, so a note over
        # the split line that no splitter could cut is reported as possibly
        # incomplete rather than as a clean whole (12-18)
        text, why = await transcribe(data, cfg, filename=filename, mime=mime,
                                     seconds=seconds, trace=trace)
        _trace(trace, "asr_unsplit", seconds=seconds)
        return text, why, {"split": False, "pieces": 1, "heard": 1 if text
                           else 0, "unsplit": True}
    _trace(trace, "asr_split", seconds=seconds, pieces=len(parts))
    heard, texts, why = 0, [], None
    for i, blob in enumerate(parts):
        text, piece_why = await transcribe(
            blob, cfg, filename=filename, mime=mime,
            seconds=min(each, max(1, seconds - i * each)), trace=trace)
        if text:
            heard += 1
            texts.append(text)
        else:
            why = why or piece_why
            _trace(trace, "asr_piece_failed", piece=i + 1, reason=piece_why)
    joined = join_seams(texts)
    info = {"split": True, "pieces": len(parts), "heard": heard}
    if not joined:
        return "", (why or "no_speech"), info
    return joined, None, info


def partial_line(info: dict, piece: int = SPLIT_PIECE) -> str:
    """What he is told when a long note was not read whole. Empty when it
    was: a note that arrived complete needs no apology."""
    if not info:
        return ""
    if info.get("unsplit"):
        return ("That was a long note and I could not cut it into pieces, so "
                "I may have missed the end of it. Send the rest as text if "
                "the ending matters.")
    if not info.get("split"):
        return ""
    heard, pieces = int(info.get("heard") or 0), int(info.get("pieces") or 0)
    if heard >= pieces:
        # EVERY PIECE CAME BACK IS NOT EVERY WORD (12-18): the split path
        # recovered 50 of 62 words on the note in docs/LONG-VOICE.md, 81%, so
        # a clean split says what happened to the note - it was read in parts
        # and a long note can lose words - instead of claiming a whole read.
        # Phrased as measurement, and true at 81% and above it.
        return (f"I read that in {pieces} parts. A long note can come back "
                "missing words, so check anything in it that matters.")
    minutes = max(1, round(heard * piece / 60))
    return (f"I heard about {minutes} of the {pieces} parts of that note - "
            f"{pieces - heard} did not come through. Send the important part "
            "as text and I will work from that.")


def _trace(trace, event: str, **kw) -> None:
    if not trace:
        return
    try:
        trace(event, **kw)
    except Exception:
        pass


def plain(reason: str) -> str:
    """The words for a reason; a reason with no entry still says something."""
    return PLAIN.get(reason or "empty", PLAIN["unavailable"])
