#!/usr/bin/env python3
"""Fetch the offline voice model for voice notes (stick/asr.py).

    python3 backend/scripts/get_asr_model.py                  # into <data>/asr
    python3 backend/scripts/get_asr_model.py --dir /some/dir

The model is whisper tiny.en as packaged for sherpa-onnx (Apache-2.0,
k2-fsa/sherpa-onnx); the weights are OpenAI's whisper (MIT). The int8 files
are the small ones and the ones asr.py loads: 103 MB on disk, 260 MB peak RSS,
about half a second to read a five-second note on a half core.

This is the offline engine, not the default. While a Groq key is configured a
voice note is transcribed by Groq's free whisper-large-v3, which reads his
accented Hinglish better than tiny.en does; the local model is what hears a
note when there is no key and no network. See docs/ASR-LOCAL.md.

The archive is pinned by name because the release is dated: re-running this
fetches the same files, not whatever was published last.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request

ASSET = "sherpa-onnx-whisper-tiny.en.tar.bz2"
URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
       "asr-models/" + ASSET)
# asr.LOCAL_FILES needs exactly these; the fp32 twins are 150 MB more for no
# accuracy a chat note can hear
KEEP = ("tiny.en-encoder.int8.onnx", "tiny.en-decoder.int8.onnx",
        "tiny.en-tokens.txt", "LICENSE", "README.md")


def fetch(url: str, dest: str) -> None:
    print(f"fetching {url}")
    with urllib.request.urlopen(url, timeout=180) as r, \
            open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    print(f"  {os.path.getsize(dest) / 1e6:.1f} MB")


def unpack(archive: str, out_dir: str) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    written = []
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar.getmembers():
            name = os.path.basename(member.name)
            if not member.isfile() or name not in KEEP:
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
    ap.add_argument("--dir", default="", help="model folder (default "
                    "<paths.data>/asr from config, else ./data/asr)")
    ap.add_argument("--url", default=URL, help="archive to fetch")
    args = ap.parse_args(argv)

    out = args.dir
    if not out:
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
        out = os.path.join(data or "data", "asr")

    with tempfile.TemporaryDirectory(prefix="asr-model-") as tmp:
        archive = os.path.join(tmp, ASSET)
        fetch(args.url, archive)
        written = unpack(archive, out)
    if not written:
        print("nothing unpacked: the archive did not hold the files "
              "asr.py loads", file=sys.stderr)
        return 1
    for path in written:
        print(f"  {os.path.basename(path)}  {os.path.getsize(path) / 1e6:.1f} MB")
    print(f"\nmodel in {out}")
    print("set asr_engine: local in config to use it, or leave it out: it is "
          "the engine a box with no speech-to-text key falls back to")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
