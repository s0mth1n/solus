#!/usr/bin/env python3
"""Fetch the local voice for voice-note replies (stick/tts.py).

    python3 backend/scripts/get_voice.py                 # into <data>/tts
    python3 backend/scripts/get_voice.py --dir /some/dir

The voice is Supertonic (MIT, Copyright (c) 2025 Supertone Inc.) as packaged
for sherpa-onnx (Apache-2.0, k2-fsa/sherpa-onnx). Both licences travel with
the files: this script writes them into the folder next to the model, and
NOTICE names them. Nothing here is paid and nothing runs at request time
except the model itself.

The archive is pinned by name because the release is dated: re-running this
fetches the same voice, not whatever was published last.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request

VERSION = "2026-03-06"
ASSET = f"sherpa-onnx-supertonic-tts-int8-{VERSION}.tar.bz2"
URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
       "tts-models/" + ASSET)
# the files tts.LOCAL_FILES needs; espeak-ng-data and the fp32 models are not
KEEP = ("duration_predictor", "text_encoder", "vector_estimator", "vocoder",
        "tts.json", "unicode_indexer", "voice.bin", "LICENSE", "README.md",
        "MODEL_CARD")


def fetch(url: str, dest: str) -> None:
    print(f"fetching {url}")
    with urllib.request.urlopen(url, timeout=120) as r, \
            open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    print(f"  {os.path.getsize(dest) / 1e6:.1f} MB")


def unpack(archive: str, out_dir: str) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    written = []
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar.getmembers():
            name = os.path.basename(member.name)
            if not member.isfile() or not name.startswith(KEEP):
                continue
            src = tar.extractfile(member)
            if src is None:
                continue
            dst = os.path.join(out_dir, name)
            with src, open(dst, "wb") as f:
                shutil.copyfileobj(src, f)
            written.append(dst)
    return written


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", default="", help="voice folder (default "
                    "<paths.data>/tts from config, else ./data/tts)")
    ap.add_argument("--url", default=URL, help="archive to fetch")
    args = ap.parse_args(argv)

    out = args.dir
    if not out:
        # <paths.data>/tts is where tts.local_dir() looks by default; the
        # config is read only from STICK_CONFIG, the path the service uses
        cfg_path = os.environ.get("STICK_CONFIG", "")
        data = ""
        if cfg_path and os.path.exists(cfg_path):
            sys.path.insert(0, os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))))
            try:
                from stick.config import load
                data = getattr(load(cfg_path), "data_dir", "")
            except Exception:
                data = ""
        out = os.path.join(data or "./data", "tts")
    out = os.path.abspath(out)

    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, ASSET)
        fetch(args.url, archive)
        written = unpack(archive, out)
    if not written:
        print("no model files in that archive", file=sys.stderr)
        return 1
    for path in sorted(written):
        print(f"  {os.path.basename(path)}  "
              f"{os.path.getsize(path) / 1e6:.1f} MB")
    print(f"\nvoice in {out}")
    print("next: pip install sherpa-onnx, and ffmpeg or opus-tools for the "
          "ogg/opus encoder")
    print("      set voice_local_dir in config if that is not <data>/tts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
