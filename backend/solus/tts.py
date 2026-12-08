"""Text to speech for voice-note replies (survey 8). Stdlib plus httpx.

Engines, in order:
  1. a keyed OpenAI-compatible /audio/speech endpoint, only when the owner
     configured cfg.tts (a key he already holds);
  2. the optional `edge-tts` package if it is installed on the host
     (free, no account). Solus never installs or downloads it; the
     read-aloud endpoint rotates its client token scheme, so the package
     owns that moving part (see docs/HOSTING.md).
No engine means no voice reply: the text reply goes out as always. Every
failure returns None with one trace line.
"""
from __future__ import annotations

import re

DEFAULT_VOICE = "en-IN-NeerjaNeural"
CHUNK = 2000
SHORT = 300          # at or under this a reply is spoken whole
ONE_LINER = 220      # the spoken part of a long reply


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


def engine(cfg) -> str | None:
    """'keyed' if cfg.tts has a key, 'edge' if edge-tts is importable."""
    t = getattr(cfg, "tts", None)
    if t is not None and getattr(t, "base_url", "") and t.api_key():
        return "keyed"
    try:
        import edge_tts  # noqa: F401
        return "edge"
    except Exception:
        return None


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


def policy(mode: str | None, voice_in: bool, text: str) -> str:
    """What goes out for a reply. mode: None/'on' (a voice note in gets a
    voice note out), 'off', 'always'. Returns 'text', 'voice' (spoken
    whole, text as caption) or 'voice+text' (spoken one-liner, then the
    full text)."""
    mode = (mode or "on").lower()
    if mode == "off" or not (text or "").strip() or not speakable(text):
        return "text"
    if mode != "always" and not voice_in:
        return "text"
    return "voice" if len(text.strip()) <= SHORT else "voice+text"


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
    """(audio bytes, extension) or None (one trace line)."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        eng = engine(cfg)
        if eng is None:
            return None
        if eng == "keyed":
            return await _keyed(text[:CHUNK], cfg.tts)
        return await _edge(text[:CHUNK], voice)
    except Exception as e:
        if trace:
            trace("tts_failed", error=f"{type(e).__name__}: {e}"[:160])
        return None
