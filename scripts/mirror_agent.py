#!/usr/bin/env python3
"""Mirror backend/solus/agent.py for readers that cannot fetch it.

The platform's only authenticated GitHub read is the contents API, which
returns an empty body above 1 MB, and agent.py is ~1.08 MB, so a research
lane cannot read the file its choke-point and ask-delivery tests live in.
This writes a manifest (size, sha256, chunk list) plus the file split into
sub-1 MB chunks under mirror/. Run it before a push; never hand-edit the
output.

    python3 scripts/mirror_agent.py
"""
import hashlib
import json
import os
import subprocess
import sys
import time

SRC = "backend/solus/agent.py"
OUT = "mirror"
CHUNK = 900_000


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main() -> int:
    try:
        data = open(SRC, "rb").read()
    except OSError as e:
        print(f"cannot read {SRC}: {e}", file=sys.stderr)
        return 1
    os.makedirs(OUT, exist_ok=True)
    for name in os.listdir(OUT):
        if name.startswith("agent.py.part-"):
            os.remove(os.path.join(OUT, name))
    parts = []
    for i in range(0, len(data), CHUNK):
        blob = data[i:i + CHUNK]
        name = f"agent.py.part-{i // CHUNK:03d}"
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(blob)
        parts.append({"name": name, "bytes": len(blob), "sha256": sha(blob)})
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        commit = ""
    man = {
        "path": SRC,
        "size_bytes": len(data),
        "sha256": sha(data),
        "chunk_size": CHUNK,
        "chunk_count": len(parts),
        "chunks": parts,
        "commit": commit,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "reassemble": "cat mirror/agent.py.part-* in name order, then check sha256",
    }
    with open(os.path.join(OUT, "agent.py.manifest.json"), "w") as f:
        json.dump(man, f, indent=2)
        f.write("\n")
    # the chunks live on the orphan branch mirror/agent; the tracked copy
    # here is one small pointer, so a push does not carry a megabyte of
    # text in every diff (main 12-11)
    ptr = {
        "mirror_branch": "mirror/agent",
        "manifest_path": "mirror/agent.py.manifest.json",
        "path": SRC,
        "size_bytes": len(data),
        "sha256": sha(data),
        "chunk_count": len(parts),
        "built_from_commit": commit,
        "built_at": man["built_at"],
        "note": "chunks are generated output on the orphan branch; run "
                "scripts/publish_mirror.sh to refresh it",
    }
    try:
        tracked = subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"], text=True)
        with open(os.path.join(OUT, "paths.txt"), "w") as f:
            f.write(tracked)
    except Exception as e:
        print(f"paths.txt not written: {e}", file=sys.stderr)
    with open(os.path.join(OUT, "POINTER.json"), "w") as f:
        json.dump(ptr, f, indent=2)
        f.write("\n")
    print(f"mirror: {len(data)} bytes, {len(parts)} parts, sha256 {man['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
