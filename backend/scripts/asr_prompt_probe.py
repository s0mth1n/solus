#!/usr/bin/env python3
"""The cheap experiment before swapping engines: does the hint decide it?

Sends the SAME Hinglish audio with several prompts and prints what each one
returns, side by side, with the word accuracy of each against the truth. If a
Hinglish hint lifts the transcript materially, whisper stays and the hint is
the fix; if it does not, the measurement stands and the engine changes.

    GROQ_API_KEY=... python3 scripts/asr_prompt_probe.py
    GROQ_API_KEY=... python3 scripts/asr_prompt_probe.py --file x.ogg --said "..."

Needs a key in the environment: nothing here reads one from disk, and the
value is never printed.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from stick import asr  # noqa: E402
from scripts.asr_accuracy import word_errors  # noqa: E402

FIX = os.path.join(BACKEND, "tests", "fixtures", "voice")

# the hint that is there now, and three candidates for the failure it has
PROMPTS = {
    "english (current)": asr.PROMPT_HINGLISH,
    "hinglish": ("Transcribe Hindi and English exactly as spoken, mixed "
                 "together. Keep Hindi words in Latin letters."),
    "devanagari": ("हिंदी और अंग्रेज़ी मिली-जुली बोली को जैसा बोला गया वैसा "
                   "लिखें। नाम और समय सही रखें।"),
    "the mangled words": ("Words that must come out right: paanch, baje, "
                          "shaam, bhej dena, phone karna hai, Suresh."),
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="asr_prompt_probe.py")
    ap.add_argument("--file", default="hinglish-call.ogg")
    ap.add_argument("--said", default="")
    ap.add_argument("--model", default="")
    a = ap.parse_args(argv)
    if not os.environ.get("GROQ_API_KEY"):
        print("no GROQ_API_KEY in the environment: nothing was sent")
        return 2
    path = a.file if os.path.isabs(a.file) else os.path.join(FIX, a.file)
    blob = open(path, "rb").read()
    truth = a.said
    if not truth:
        recorded = json.load(open(os.path.join(FIX, "recorded.json"),
                                  encoding="utf-8"))
        truth = (recorded.get(os.path.basename(path).replace(".ogg", ""))
                 or {}).get("said", "")
    import asyncio

    async def go():
        rows = []
        for label, prompt in PROMPTS.items():
            cfg = _cfg(prompt, a.model)
            try:
                heard = await asr.transcribe(blob, cfg, filename="voice.ogg")
            except Exception as e:               # noqa: BLE001 - report it
                heard = f"<failed: {type(e).__name__}>"
            err, n = word_errors(truth, heard) if truth else (0, 1)
            rows.append((label, heard, err, n))
        return rows

    for label, heard, err, n in asyncio.run(go()):
        acc = f"{100 * (1 - err / n):.0f}% of words right" if truth else ""
        print(f"== {label}  {acc}")
        print(f"   {heard}")
    if truth:
        print(f"\ntruth: {truth}")
    return 0


def _cfg(prompt: str, model: str):
    import types
    return types.SimpleNamespace(
        asr=types.SimpleNamespace(
            api_key=lambda: os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com/openai/v1/audio/transcriptions",
            model=model or "whisper-large-v3",
            language="", prompt=prompt),
        asr_language="", asr_prompt="")


if __name__ == "__main__":
    sys.exit(main())
