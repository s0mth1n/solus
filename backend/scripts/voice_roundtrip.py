#!/usr/bin/env python3
"""Run a real voice note through the real path and print what came back.

    python3 backend/scripts/voice_roundtrip.py                # the inbox
    python3 backend/scripts/voice_roundtrip.py --dir SOMEWHERE
    python3 backend/scripts/voice_roundtrip.py --engine local --front-door
    python3 backend/scripts/voice_roundtrip.py FILE.ogg

Why this exists: the offline engine is measurably worse on Hinglish than the
cloud one (docs/ASR-LOCAL.md has the numbers), and a post-pass that might fix
it cannot be judged on synthetic audio - a synthetic voice has no accent. This
harness is how one real note settles it, so nobody has to argue from a
recording the model has already seen.

For every note it prints, in order:
  1. what each configured engine heard, word for word;
  2. where the engines disagree, word by word - the words a post-pass would
     have to recover, if one is ever written;
  3. the Hinglish vocabulary entries that appear in the transcript (the only
     normalisation hook that exists today);
  4. with --front-door, what the product would actually say: the echo he sees
     and the reply that goes out, through the real handle() path.

Synthetic audio proves the plumbing and nothing about the accent. Say so when
you report a run on it.
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import os
import sys
import types

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

INBOX = os.path.join(BACKEND, "tests", "fixtures", "voice", "inbox")
AUDIO = (".ogg", ".oga", ".opus", ".wav", ".mp3", ".m4a", ".webm", ".flac")


def _mime(path: str) -> str:
    low = path.lower()
    if low.endswith((".ogg", ".oga", ".opus")):
        return "audio/ogg"
    if low.endswith(".wav"):
        return "audio/wav"
    if low.endswith((".m4a", ".mp4")):
        return "audio/mp4"
    if low.endswith(".mp3"):
        return "audio/mpeg"
    if low.endswith(".webm"):
        return "audio/webm"
    if low.endswith(".flac"):
        return "audio/flac"
    return ""


def cfg_for(engine: str, model_dir: str = "", data_dir: str = ""):
    """A config with just the fields the transcriber reads."""
    return types.SimpleNamespace(
        asr=None, providers=(), asr_engine=engine,
        asr_local_dir=model_dir, asr_language="", asr_prompt="",
        voice_max_mb=25, voice_max_seconds=900, data_dir=data_dir,
        voice_local_dir=os.path.join(data_dir, "tts") if data_dir else "",
        voice_style=0, voice_speed=1.0, tts=None)


def hear(path: str, cfg) -> tuple[str, str | None]:
    from solus import asr
    with open(path, "rb") as f:
        blob = f.read()
    return asyncio.run(asr.transcribe(
        blob, cfg, filename=os.path.basename(path), mime=_mime(path)))


def disagreement(a: str, b: str, aname: str, bname: str) -> list:
    """The words the two transcripts do not share, in order. This is the
    surface a post-pass would work on: every line is a word one engine heard
    and the other did not."""
    out = []
    for line in difflib.ndiff((a or "").split(), (b or "").split()):
        if line.startswith("- "):
            out.append(f"{aname} only: {line[2:]}")
        elif line.startswith("+ "):
            out.append(f"{bname} only: {line[2:]}")
    return out


def vocab_hits(text: str) -> list:
    from solus import asr
    low = (text or "").lower()
    return [w for w in asr.hinglish_vocab() if w.lower() in low]


def front_door(path: str, cfg) -> list:
    """What the product says: the real handle() path with a model that does
    not answer, so the output is the transcript path itself (the wait note,
    the echo, the refusal line) and not a model's words."""
    sys.path.insert(0, os.path.join(BACKEND, "tests"))
    import tempfile
    from pathlib import Path
    from test_core import make_app
    tmp = tempfile.mkdtemp(prefix="voice-lab-")
    app, srv = make_app(Path(tmp), {"front": [{"content": "(no answer: the "
                                              "harness stops at the turn)"}]})
    app.cfg.asr = None
    app.cfg.asr_engine = cfg.asr_engine
    app.cfg.asr_local_dir = cfg.asr_local_dir
    blob = open(path, "rb").read()

    async def file_bytes(fid):
        return blob

    app.tg.file_bytes = file_bytes
    # the harness reports the messages, not the app's trace: a wall of JSON
    # between two lines of output is how a harness stops being read
    app.trace = lambda *a, **k: None

    async def go():
        await app.handle({"voice_file_id": "v", "message_id": 1, "text": "",
                          "voice_duration": 0, "voice_mime": _mime(path)})
        await asyncio.sleep(0.6)

    import contextlib
    import io
    try:
        # the app's own trace prints JSON to stdout; the harness reports the
        # messages, so the trace is swallowed rather than mixed into them
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(asyncio.wait_for(go(), timeout=180))
    finally:
        srv.stop()
    return [t[1] for t in app.tg.sent if t[0] == "text"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", help="notes to run (default: the inbox)")
    ap.add_argument("--dir", default=INBOX, help=f"folder of notes (default "
                    f"{os.path.relpath(INBOX, BACKEND)})")
    ap.add_argument("--engine", default="both",
                    choices=("both", "cloud", "local"),
                    help="which transcriber(s) to run")
    ap.add_argument("--model-dir", default=os.environ.get(
        "SOLUS_ASR_MODEL_DIR", ""), help="local model folder (default "
        "$SOLUS_ASR_MODEL_DIR or <repo>/data/asr)")
    ap.add_argument("--front-door", action="store_true",
                    help="also run each note through the product's own path")
    args = ap.parse_args(argv)

    model_dir = args.model_dir or os.path.join(
        os.path.dirname(BACKEND), "data", "asr")
    files = args.files or sorted(
        os.path.join(args.dir, n) for n in os.listdir(args.dir)
        if n.lower().endswith(AUDIO)) if os.path.isdir(args.dir) else args.files
    if not files:
        print(f"no notes in {args.dir}.\n"
              "Drop a real Hinglish voice note there (ogg/opus from Telegram "
              "is ideal) and run this again.\n"
              "Synthetic audio proves the plumbing, never the accent.",
              file=sys.stderr)
        return 2

    engines = []
    if args.engine in ("both", "cloud"):
        engines.append(("cloud", cfg_for("http")))
    if args.engine in ("both", "local"):
        local = cfg_for("local", model_dir)
        from solus import asr
        if asr.local_ready(local):
            engines.append(("local", local))
        elif args.engine == "local":
            print(f"no local model in {model_dir}: run "
                  "backend/scripts/get_asr_model.py first", file=sys.stderr)
            return 2
        else:
            print(f"(local engine skipped: no model in {model_dir})")

    for path in files:
        print("=" * 72)
        print(os.path.basename(path))
        heard = {}
        for name, cfg in engines:
            try:
                text, why = hear(path, cfg)
            except Exception as e:      # noqa: BLE001 - the harness reports it
                text, why = "", f"{type(e).__name__}: {e}"
            heard[name] = text
            print(f"\n  {name}: " + (text if text else f"-- no transcript ({why})"))
            if text:
                print(f"  {name} (word for word): {text!r}")
        if len(heard) == 2:
            lines = disagreement(heard["cloud"], heard["local"],
                                 "cloud", "local")
            print("\n  where the engines disagree (the words a post-pass "
                  "would have to recover):")
            for line in lines or ["  (they agree)"]:
                print("    " + line)
        best = heard.get("cloud") or heard.get("local") or ""
        print("\n  vocabulary hits: " + (", ".join(vocab_hits(best)) or "none"))
        if args.front_door:
            # the front door runs on the engine that actually heard the note,
            # so a box with no cloud key still exercises the real path
            use = next((c for n, c in engines if heard.get(n)), engines[0][1])
            print("\n  through the product:")
            for line in front_door(path, use):
                print("    " + " ".join(line.split()))
    print("\nA post-pass is not implemented: the lines above are what one would "
          "have to change, and one real note decides whether it can reach the "
          "cloud transcript (docs/ASR-LOCAL.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
