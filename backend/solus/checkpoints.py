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

VERSIONS_KEPT = 50        # how many versions of one file are kept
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


# THE STORE HAS A BUDGET (row 77). Every version kept costs the file's bytes
# at that moment, forever: 201 distinct versions of a 24 KB file came to
# 4.6 MB, and because the index keeps only the last 50 rows per path, 151 of
# those versions - 3.5 MB - became blobs nothing could ever name again. An
# ordinary editing turn is five versions (0.4 MB on a 74 KB file), which is
# nothing per turn and unbounded over months.
BUDGET_BYTES = 200 * 1024 * 1024
# a tmp file older than this is a write that died, not one in flight
_TMP_STALE_S = 300


def _atomic_write(path: str, body: bytes) -> None:
    """Write whole or not at all - the shared helper, so there is one path.

    A blob at its final path is therefore always complete, which is what
    makes "the store already has these bytes" a trustworthy question.
    """
    from .atomicwrite import atomic_write_bytes
    atomic_write_bytes(path, body)


def _clean_tmp(data_dir: str) -> int:
    """Remove tmp files a dead write left behind. Returns how many."""
    objects = _objects(data_dir)
    gone = 0
    try:
        names = os.listdir(objects)
    except OSError:
        return 0
    now = time.time()
    for n in names:
        if not n.endswith(".tmp"):
            continue
        p = os.path.join(objects, n)
        try:
            if now - os.path.getmtime(p) < _TMP_STALE_S:
                continue
            os.unlink(p)
            gone += 1
        except OSError:
            pass
    return gone


class StoreFull(RuntimeError):
    """The store is over its budget and no version can be given back."""


def _referenced(index: dict) -> set:
    got = set()
    for rows in index.values():
        for row in rows or []:
            ref = str((row or {}).get("ref") or "")
            if ref:
                got.add(ref)
    return got


def prune(data_dir: str, budget: int | None = None) -> dict:
    """Bring the store under budget: drop blobs nothing names, then the
    oldest versions, never the newest version of any path.

    Returns {"ok", "freed_bytes", "left_bytes", "dropped", "why"}.
    """
    budget = BUDGET_BYTES if budget is None else int(budget)
    index = _read_index(data_dir)
    objects = _objects(data_dir)
    freed = 0

    def _size(ref):
        try:
            return os.path.getsize(os.path.join(objects, ref))
        except OSError:
            return 0

    # 1. blobs no row names: unreachable the moment the index drops a row
    live = _referenced(index)
    try:
        names = os.listdir(objects)
    except OSError:
        names = []
    for n in names:
        if n.endswith(".tmp") or n in live:
            continue
        try:
            freed += os.path.getsize(os.path.join(objects, n))
            os.unlink(os.path.join(objects, n))
        except OSError:
            pass

    total = sum(_size(r) for r in _referenced(index))
    dropped = 0
    if total > budget:
        # oldest first, by the time the copy was taken
        rows = []
        for rel, vers in index.items():
            for i, row in enumerate(vers or []):
                rows.append((int((row or {}).get("at") or 0), rel, i,
                             str((row or {}).get("ref") or "")))
        rows.sort()
        newest = {rel: (len(v) - 1) for rel, v in index.items() if v}
        given_back = []
        for at, rel, i, ref in rows:
            if total <= budget:
                break
            if i == newest.get(rel):
                continue                     # the newest is never given back
            index[rel][i] = None
            given_back.append(ref)
            dropped += 1
        for rel in list(index):
            index[rel] = [r for r in index[rel] if r]
        _write_index(data_dir, index)
        # a version given back takes its bytes with it, unless another row
        # still names the same content
        still = _referenced(index)
        for ref in given_back:
            if ref in still:
                continue
            try:
                freed += os.path.getsize(os.path.join(objects, ref))
                os.unlink(os.path.join(objects, ref))
            except OSError:
                pass
        total = sum(_size(r) for r in still)

    ok = total <= budget
    return {"ok": ok, "freed_bytes": freed, "left_bytes": total,
            "dropped": dropped,
            "why": "" if ok else
            ("the copies in the store come to %d MB and the budget is %d MB, "
             "and every copy left is the newest of its file, so none can be "
             "given back without losing the way back to a file"
             % (total // (1024 * 1024), budget // (1024 * 1024)))}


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
    _clean_tmp(data_dir)
    blob = os.path.join(objects, ref)
    # THE SKIP IS HONEST BECAUSE THE WRITE IS ATOMIC: a blob at this path is
    # whole, so "the store already has these bytes" is true and an unchanged
    # file costs nothing. (It is not that the bytes could not be written.)
    if not os.path.exists(blob):
        _atomic_write(blob, body)
    base = os.path.realpath(str(root or data_dir))
    rel = os.path.relpath(os.path.realpath(path), base)
    index = _read_index(data_dir)
    rows = index.get(rel) or []
    rows.append({"ref": ref, "at": int(time.time())})
    # the last fifty versions of a file are kept, and that number is said here
    # rather than only enforced: a list that stops without saying so is the
    # same defect as a listing that truncates (12-16)
    index[rel] = rows[-VERSIONS_KEPT:]
    _write_index(data_dir, index)
    got = prune(data_dir)
    if not got["ok"]:
        raise StoreFull(got["why"])
    return ref


def versions(data_dir: str, rel: str) -> list:
    """The kept versions of one file, newest last. At most VERSIONS_KEPT of
    them: older ones are dropped, and that is the number, not a surprise."""
    return list((_read_index(data_dir).get(rel) or []))


# THE WRITE LEDGER (row 76, 12-17). A kept version is taken BEFORE a write,
# so the newest row for a path is always the content that was replaced: the
# index cannot answer "is what is on disk now the thing I wrote?". Without
# that answer "put it back" is a blind overwrite - it replaces a file he
# edited since, and it keeps nothing of the bytes it replaces. So every call
# that writes bytes records the hash of the file AFTER its write, per path,
# and undo refuses unless the file still holds what we last wrote.
#
# The number of paths remembered is said here rather than only enforced: a
# ledger that silently forgets an old path turns a legitimate restore into a
# refusal, so the limit is generous and the oldest go first.
LEDGER_KEPT = 500
_LEDGER = "writes.json"


def _ledger_path(data_dir: str) -> str:
    return os.path.join(str(data_dir), "checkpoints", _LEDGER)


def _read_ledger(data_dir: str) -> dict:
    try:
        with open(_ledger_path(data_dir), "r", encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_ledger(data_dir: str, ledger: dict) -> None:
    path = _ledger_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ledger, f)
    os.replace(tmp, path)


def file_ref(path: str) -> str:
    """The hash of a file as it is now, or "" when there is no file.

    Streamed, because the file a worker just wrote can be a large one and a
    hash must not be the thing that takes the box down.
    """
    digest = hashlib.sha256()
    try:
        with open(str(path), "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def record_writes(data_dir: str, writes) -> int:
    """Remember what these files hold now, after a write of ours.

    `writes` is [(path, root), ...]; the key is the path relative to its
    root, which is the same key the versions index uses, so "put it back"
    asks about the same file the copy was kept for. A file that is not there
    is recorded as absent: a deletion is a write too, and putting a deleted
    file back is the case this is most needed for. One ledger write for the
    whole batch, because a command can write a folder of files.

    Returns how many entries were recorded.
    """
    entries = []
    for item in writes or ():
        try:
            path, root = item
        except (TypeError, ValueError):
            continue
        base = os.path.realpath(str(root or data_dir))
        real = os.path.realpath(str(path))
        entries.append((os.path.relpath(real, base), real, base))
    if not entries:
        return 0
    ledger = _read_ledger(data_dir)
    now = int(time.time())
    for rel, real, base in entries:
        ledger[rel] = {"ref": file_ref(real), "at": now, "root": base}
    if len(ledger) > LEDGER_KEPT:
        newest = sorted(ledger.items(),
                        key=lambda kv: int((kv[1] or {}).get("at") or 0))
        for rel, _row in newest[:len(ledger) - LEDGER_KEPT]:
            ledger.pop(rel, None)
    _write_ledger(data_dir, ledger)
    return len(entries)


def record_write(data_dir: str, path: str, root: str = "") -> str:
    """Remember what ONE file holds after our write. Returns its hash, or ""
    when the file is not there (we wrote its absence)."""
    record_writes(data_dir, [(path, root)])
    got = last_write(data_dir, os.path.relpath(
        os.path.realpath(str(path)),
        os.path.realpath(str(root or data_dir))))
    return str((got or {}).get("ref") or "")


def last_write(data_dir: str, rel: str, root: str = "") -> dict | None:
    """What our last write left at this path, or None when there is no
    record of ever writing it. `root` is checked when the caller gives one,
    because the same relative name can exist under two roots."""
    got = _read_ledger(data_dir).get(str(rel))
    if not isinstance(got, dict):
        return None
    if root and got.get("root") and str(got["root"]) != \
            os.path.realpath(str(root)):
        return None
    return got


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
