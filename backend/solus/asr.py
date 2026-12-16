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


class AsrError(Exception):
    """A transcription attempt that produced no text, with its reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Asr:
    """One resolved transcription plan: where, with which key, which model."""
    provider: str
    base_url: str
    model: str
    key: str
    language: str = ""
    prompt: str = ""
    max_mb: int = DEFAULT_MAX_MB
    max_seconds: int = DEFAULT_MAX_SECONDS

    @property
    def configured(self) -> bool:
        return bool(self.key and self.base_url and self.model)

    @property
    def endpoint(self) -> str:
        base = (self.base_url or "").rstrip("/")
        if base.endswith("/audio/transcriptions"):
            return base          # already a complete endpoint
        return base + "/audio/transcriptions"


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
    """The plan for this box, or None when there is no key to transcribe with.

    Explicit ``cfg.asr`` wins. Otherwise a Groq key he already holds is used
    with Groq's free whisper model: voice notes then work with no new
    configuration, which is the gap the comparison named.
    """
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
                prompt: str = "") -> tuple[int, bytes]:
    """One multipart upload. Module-level so a test can stand in for it."""
    import httpx
    fields = {"model": model}
    if language:
        fields["language"] = language
    if prompt:
        fields["prompt"] = prompt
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
    headers = {"Authorization": f"Bearer {plan.key}"}
    payload = mime_for(filename, mime)
    last = "unavailable"
    for attempt in range(len(BACKOFF) + 1):
        try:
            code, body = await _post(plan.endpoint, headers,
                                     f"voice.{fmt}", data, payload,
                                     plan.model, plan.language, plan.prompt)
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
            # the audio was refused: too big, too long, a codec it cannot
            # decode, or nothing it could read inside. Not a service outage,
            # so it is not reported as one
            _trace(trace, "asr_rejected", code=code)
            return "", "rejected"
        if code != 200:
            _trace(trace, "asr_http", code=code)
            return "", "unavailable"
        text, why = _text_of(body)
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
        text, why = await transcribe(data, cfg, filename=filename, mime=mime,
                                     seconds=seconds, trace=trace)
        return text, why, {"split": False, "pieces": 1, "heard": 1 if text
                           else 0}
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
    if not info or not info.get("split"):
        return ""
    heard, pieces = int(info.get("heard") or 0), int(info.get("pieces") or 0)
    if heard >= pieces:
        return ""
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
