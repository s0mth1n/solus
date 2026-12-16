"""The copy of a file as it was, before a tool overwrites it.

A worker that rewrites a file leaves nothing of what was there: the previous
content is gone the moment the write lands, and "put it back" has nothing to
put back. This keeps the bytes of every version a tool replaces, and restores
one by name.

The two validators are ported from Hermes's agent/checkpoints/manager.py
(_validate_commit_hash and _validate_file_path, MIT): a reference that starts
with "-" is a git flag rather than a revision, and a path that resolves outside
the working directory is not a file to restore. Their storage layout - a
shadow git repository per project with pruning, indexes and refs - is left
behind: this needs a folder of content-addressed bytes and a small index, not
a second version control system. Their cases are kept.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

# a reference is 4-64 hex characters and never a flag (Hermes: _MIN_HASH=4)
_REF_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


def validate_ref(ref: str):
    """(ok, why). A ref that starts with "-" would be read as a flag."""
    if not ref or not str(ref).strip():
        return False, "Empty reference"
    ref = str(ref).strip()
    if ref.startswith("-"):
        return False, f"Invalid reference (must not start with '-'): {ref!r}"
    if not _REF_RE.match(ref):
        return False, f"Invalid reference (expected 4-64 hex characters): {ref!r}"
    return True, ""


def validate_rel_path(rel: str, root: str):
    """(ok, why). A relative path that stays inside root, or nothing."""
    if not rel or not str(rel).strip():
        return False, "Empty file path"
    rel = str(rel).strip()
    if os.path.isabs(rel):
        return False, f"File path must be relative, got absolute path: {rel!r}"
    base = os.path.realpath(root)
    got = os.path.realpath(os.path.join(base, rel))
    if got != base and not got.startswith(base + os.sep):
        return False, (f"File path escapes the working directory via "
                       f"traversal: {rel!r}")
    return True, ""


def _objects(data_dir: str) -> str:
    return os.path.join(str(data_dir), "checkpoints", "objects")


def _index_path(data_dir: str) -> str:
    return os.path.join(str(data_dir), "checkpoints", "index.json")


def _read_index(data_dir: str) -> dict:
    try:
        with open(_index_path(data_dir), "r", encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_index(data_dir: str, index: dict) -> None:
    path = _index_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(index, f)
    os.replace(tmp, path)


def snapshot(data_dir: str, path: str, root: str = "") -> str:
    """Keep the bytes this file has now, before it is overwritten. Returns the
    reference (their commit hash, in our shape) or "" when there was nothing
    to keep - a file that does not exist yet has no previous version."""
    path = str(path)
    try:
        with open(path, "rb") as f:
            body = f.read()
    except OSError:
        return ""
    ref = hashlib.sha256(body).hexdigest()
    objects = _objects(data_dir)
    os.makedirs(objects, exist_ok=True)
    blob = os.path.join(objects, ref)
    if not os.path.exists(blob):
        tmp = blob + ".tmp"
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, blob)
    base = os.path.realpath(str(root or data_dir))
    rel = os.path.relpath(os.path.realpath(path), base)
    index = _read_index(data_dir)
    rows = index.get(rel) or []
    rows.append({"ref": ref, "at": int(time.time())})
    index[rel] = rows[-50:]
    _write_index(data_dir, index)
    return ref


def versions(data_dir: str, rel: str) -> list:
    """The kept versions of one file, newest last."""
    return list((_read_index(data_dir).get(rel) or []))


def undo(data_dir: str, ref: str, rel: str, root: str = "") -> dict:
    """Put a kept version back. Both the reference and the path are validated
    first, in that order, exactly as the peer does: a flag is not a reference
    and a path outside the folder is not a file to restore."""
    ok, why = validate_ref(ref)
    if not ok:
        return {"ok": False, "error": why}
    base = str(root or data_dir)
    ok, why = validate_rel_path(rel, base)
    if not ok:
        return {"ok": False, "error": why}
    ref = str(ref).strip().lower()
    blob = os.path.join(_objects(data_dir), ref)
    if not os.path.exists(blob):
        return {"ok": False, "error": f"No kept version {ref!r}"}
    target = os.path.realpath(os.path.join(base, rel))
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(blob, "rb") as f:
        body = f.read()
    tmp = target + ".tmp"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, target)
    return {"ok": True, "path": target, "ref": ref, "bytes": len(body)}
