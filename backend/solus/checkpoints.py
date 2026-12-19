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

    # 1. blobs no row names: unreachable the moment the index drops a row.
    # A task manifest's copies are names too (row 76, 12-19), or the next
    # snapshot would delete the way back from what a task changed.
    tasks = _task_refs(data_dir)
    live = _referenced(index) | tasks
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

    total = sum(_size(r) for r in (_referenced(index) | tasks))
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
        still = _referenced(index) | tasks
        for ref in given_back:
            if ref in still:
                continue
            try:
                freed += os.path.getsize(os.path.join(objects, ref))
                os.unlink(os.path.join(objects, ref))
            except OSError:
                pass
        total = sum(_size(r) for r in still)
    if total > budget and tasks:
        total, n = _give_back_task_copies(data_dir, index, budget, _size)
        dropped += n

    ok = total <= budget
    return {"ok": ok, "freed_bytes": freed, "left_bytes": total,
            "dropped": dropped,
            "why": "" if ok else
            ("the copies in the store come to %d MB and the budget is %d MB, "
             "and every copy left is the newest of its file, so none can be "
             "given back without losing the way back to a file"
             % (total // (1024 * 1024), budget // (1024 * 1024)))}


def _give_back_task_copies(data_dir: str, index: dict, budget: int,
                           _size) -> tuple:
    """Over budget with every versions row already the newest of its file:
    give back the copies of the OLDEST tasks, never the newest task's. The
    manifest keeps the row and says why its copy went, so the list tells him
    rather than offering a put-back that would fail (docs/BUDGET.md: nothing
    goes without a record of it). Returns (bytes left, rows given back)."""
    mans = list_tasks(data_dir)
    n = 0
    for man in reversed(mans[1:]):            # oldest first, newest kept
        live = _referenced(index) | _task_refs(data_dir)
        if sum(_size(r) for r in live) <= budget:
            break
        man["pending"] = {}
        man["pending_bytes"] = 0
        for row in (man.get("changes") or {}).values():
            if row.get("before"):
                row["before"], row["why"] = None, WHY_GIVEN_BACK
                n += 1
        _write_task(data_dir, man)
    live = _referenced(index) | _task_refs(data_dir)
    objects = _objects(data_dir)
    for name in os.listdir(objects) if os.path.isdir(objects) else ():
        if name.endswith(".tmp") or name in live:
            continue
        try:
            os.unlink(os.path.join(objects, name))
        except OSError:
            pass
    return sum(_size(r) for r in live), n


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
    """The writes ledger: what each task left at each path.

    NO LEDGER AND AN UNREADABLE LEDGER ARE DIFFERENT ANSWERS (issue #180). No
    file means nothing has been written yet, and {} is the truth. A ledger that
    is there and cannot be read or parsed means the record of what was changed
    is unknown, and answering {} there lets "undo the last task" tell him there
    is nothing to undo while the files were changed."""
    from .unreadable import Unreadable
    try:
        with open(_ledger_path(data_dir), "r", encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise Unreadable("the record of what tasks wrote", e) from e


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


# TASK CHECKPOINTS (row 76, 12-19). The versions index answers "what was this
# one file before a write"; nothing answered "what did that task change, and
# put all of it back". Hermes keeps a checkpoint base per project and prints
# an undo hint after a change; ours is per TASK, because a task is the unit
# he asks about ("undo what the last task did"). Each task gets one manifest:
# every file it wrote, edited, created or deleted, with the bytes the file had
# BEFORE the task first touched it - taken once per task, so a file the task
# edits five times goes back to how he had it, not to the task's fourth draft.
#
# The bounds are said here rather than only enforced, the same as the store's
# (docs/BUDGET.md): a copy over the per-file cap, or past the task's byte or
# file budget, is not taken, and the manifest SAYS it was not, so the list
# never offers a way back that does not exist.
TASK_FILE_MAX_BYTES = 8 * 1024 * 1024     # one file's copy
TASK_BYTES_MAX = 32 * 1024 * 1024         # all copies one task keeps
TASK_FILES_MAX = 300                      # changes one task records
TASKS_KEPT = 20                           # task manifests kept, newest
_TASK_KEY_RE = re.compile(r"^(task|turn)-[0-9]{1,24}$")

WHY_TOO_BIG = "it was over the %d MB a single copy may take" % (
    TASK_FILE_MAX_BYTES // (1024 * 1024))
WHY_BUDGET = "the task had used its %d MB of copies" % (
    TASK_BYTES_MAX // (1024 * 1024))
WHY_UNSEEN = "no copy was taken before it changed"
WHY_GIVEN_BACK = ("its copy was given back to keep the checkpoint store "
                  "under its budget")


def task_key_ok(key: str) -> bool:
    """A manifest name is a task key and nothing else: it becomes a file
    name, so a key that could climb out of the folder is refused here."""
    return bool(_TASK_KEY_RE.match(str(key or "")))


def _tasks_dir(data_dir: str) -> str:
    return os.path.join(str(data_dir), "checkpoints", "tasks")


def read_task(data_dir: str, key: str) -> dict | None:
    if not task_key_ok(key):
        return None
    try:
        with open(os.path.join(_tasks_dir(data_dir), key + ".json"),
                  "r", encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):
        return None


def _write_task(data_dir: str, man: dict) -> None:
    key = str(man.get("key") or "")
    if not task_key_ok(key):
        return
    os.makedirs(_tasks_dir(data_dir), exist_ok=True)
    _atomic_write(os.path.join(_tasks_dir(data_dir), key + ".json"),
                  json.dumps(man).encode("utf-8"))


def list_tasks(data_dir: str) -> list:
    """Every task manifest kept, newest change first."""
    got = []
    from .unreadable import Unreadable
    try:
        names = os.listdir(_tasks_dir(data_dir))
    except FileNotFoundError:
        return []                     # no task has been kept yet: the truth
    except OSError as e:
        raise Unreadable("the kept task manifests", e) from e
    for n in names:
        if n.endswith(".json") and task_key_ok(n[:-5]):
            man = read_task(data_dir, n[:-5])
            if man:
                got.append(man)
    # nanoseconds break the tie two tasks in the same second would have, so
    # "the newest task" (the one prune never gives back) is never a coin flip
    got.sort(key=lambda m: (int(m.get("updated_ns") or 0),
                            int(m.get("updated") or 0)), reverse=True)
    return got


def _task_refs(data_dir: str) -> set:
    """Every blob a task manifest still names: a copy taken for a task is as
    live as a versions row, or prune would delete it as unreferenced."""
    got = set()
    for man in list_tasks(data_dir):
        for row in (man.get("pending") or {}).values():
            if (row or {}).get("ref"):
                got.add(str(row["ref"]))
        for row in (man.get("changes") or {}).values():
            if (row or {}).get("before"):
                got.add(str(row["before"]))
    return got


def _new_task(key: str, label: str) -> dict:
    now = int(time.time())
    return {"key": key, "label": label or key, "started": now,
            "updated": now, "updated_ns": time.time_ns(),
            "pending": {}, "pending_bytes": 0,
            "changes": {}, "untracked": 0}


def _rotate(data_dir: str, keep_key: str) -> None:
    """Keep the newest TASKS_KEPT manifests; the rest go, with their copies
    (prune drops the blobs nothing names any more)."""
    mans = list_tasks(data_dir)
    for man in mans[TASKS_KEPT:]:
        if man.get("key") == keep_key:
            continue
        try:
            os.unlink(os.path.join(_tasks_dir(data_dir),
                                   str(man["key"]) + ".json"))
        except OSError:
            pass


def task_prepare(data_dir: str, key: str, files: dict, label: str = "",
                 read_ok=None) -> dict:
    """Copy, ONCE per task, the bytes of the files a call might change.

    `files` is {abs_path: (size, mtime_ns)} - the state just before the
    call. A file already in this task's changes keeps its first copy; a file
    whose (size, mtime) still matches the copy taken earlier in the task is
    not read again, so after the first call this costs a stat walk.
    Returns the manifest.
    """
    if not task_key_ok(key):
        return {}
    man = read_task(data_dir, key)
    fresh = man is None
    if fresh:
        man = _new_task(key, label)
    pending = man.setdefault("pending", {})
    changes = man.setdefault("changes", {})
    used = int(man.get("pending_bytes") or 0)
    dirty = fresh
    objects = _objects(data_dir)
    for path, sig in sorted(files.items()):
        if path in changes:
            continue
        sig = [int(sig[0]), int(sig[1])]
        row = pending.get(path)
        if row and row.get("sig") == sig and os.path.exists(
                os.path.join(objects, str(row.get("ref") or "x"))):
            continue
        if sig[0] > TASK_FILE_MAX_BYTES:
            pending[path] = {"sig": sig, "ref": "", "why": WHY_TOO_BIG}
            dirty = True
            continue
        if used + sig[0] > TASK_BYTES_MAX:
            pending[path] = {"sig": sig, "ref": "", "why": WHY_BUDGET}
            dirty = True
            continue
        if read_ok is not None and not read_ok(path):
            continue
        try:
            with open(path, "rb") as f:
                body = f.read(TASK_FILE_MAX_BYTES + 1)
        except OSError:
            continue
        ref = hashlib.sha256(body).hexdigest()
        os.makedirs(objects, exist_ok=True)
        blob = os.path.join(objects, ref)
        if not os.path.exists(blob):
            _atomic_write(blob, body)
        pending[path] = {"sig": sig, "ref": ref}
        used += len(body)
        dirty = True
    man["pending_bytes"] = used
    if dirty:
        _write_task(data_dir, man)
        if fresh:
            _rotate(data_dir, key)
            try:
                prune(data_dir)       # the rotated tasks' copies go now
            except Exception:         # noqa: BLE001 - a copy that was kept
                pass
    return man


def task_record(data_dir: str, key: str, before: dict, after: dict,
                root_of, label: str = "") -> list:
    """Record what one call changed, from the state before and after it.

    `root_of(path)` gives the allowed root a path belongs to. A path the task
    already changed keeps its first "before" and only moves its "after", so
    the way back is always to how the file was before the task. Returns the
    newly recorded changes as [(path, kind)], kind in created / edited /
    deleted.
    """
    if not task_key_ok(key):
        return []
    changed = [p for p, sig in after.items() if before.get(p) != sig]
    gone = [p for p in before if p not in after]
    if not changed and not gone:
        return []
    man = read_task(data_dir, key) or _new_task(key, label)
    changes = man.setdefault("changes", {})
    pending = man.setdefault("pending", {})
    objects = _objects(data_dir)
    now = int(time.time())
    new = []
    for path in sorted(changed + gone):
        now_ref = file_ref(path) if path in after else ""
        row = changes.get(path)
        if row is not None:
            row["after"] = now_ref
            row["at"] = now
            row.pop("undone", None)
            continue
        if len(changes) >= TASK_FILES_MAX:
            man["untracked"] = int(man.get("untracked") or 0) + 1
            continue
        root = os.path.realpath(str(root_of(path)))
        rel = os.path.relpath(os.path.realpath(path), root)
        if path not in before:
            kind, ref, why = "created", "", ""
        else:
            kind = "deleted" if path in gone else "edited"
            got = pending.get(path) or {}
            sig = [int(before[path][0]), int(before[path][1])]
            ref = str(got.get("ref") or "")
            why = ""
            if not ref or got.get("sig") != sig or not os.path.exists(
                    os.path.join(objects, ref)):
                ref, why = None, str(got.get("why") or WHY_UNSEEN)
        changes[path] = {"root": root, "rel": rel, "kind": kind,
                         "before": ref, "why": why, "after": now_ref,
                         "at": now}
        pending.pop(path, None)
        new.append((path, kind))
    man["updated"] = now
    man["updated_ns"] = time.time_ns()
    _write_task(data_dir, man)
    return new


def undo_hint(data_dir: str, key: str) -> str:
    """One sentence for the end of a task that changed files (Hermes prints
    the same after a change): how many, and how to put them back."""
    man = read_task(data_dir, key) or {}
    rows = [r for r in (man.get("changes") or {}).values()
            if not r.get("undone")]
    if not rows:
        return ""
    back = sum(1 for r in rows if r.get("before") is not None)
    n = len(rows)
    line = ("This task changed %d file%s; task_changes with action undo "
            "puts %s back as %s before the task" % (
                n, "" if n == 1 else "s",
                "it" if n == 1 else ("all %d" % back if back == n
                                     else "%d of them" % back),
                "it was" if n == 1 else "they were"))
    if back < n and n > 1:
        line += " (%d had no copy kept)" % (n - back)
    elif back < n:
        line = ("This task changed 1 file, and no copy of it was kept, so "
                "it cannot be put back")
    return line + "."


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def task_target(row: dict, allowed_roots) -> tuple:
    """(target, why). The file a change row names, if it may be touched.

    Three refusals, each with its reason: the row's root is not one of the
    folders a task may write (a manifest edited by hand, or a root that has
    since been moved), the relative name climbs out of its root, or a link
    sits anywhere on the way - a symlink planted after the task would turn
    "put it back" into a write somewhere else.
    """
    root = os.path.realpath(str(row.get("root") or ""))
    allowed = [os.path.realpath(str(r)) for r in allowed_roots if r]
    if not row.get("root") or not any(_inside(root, a) for a in allowed):
        return "", "it is outside the folders a task may change"
    if not os.path.isdir(root):
        # a worker's scratch goes when its task ends: recreating the folder
        # to put a file back into it would restore something nobody reads
        return "", "the folder it was in is gone (a task's scratch folder " \
                   "goes when the task ends)"
    rel = str(row.get("rel") or "")
    ok, why = validate_rel_path(rel, root)
    if not ok:
        return "", why
    target = os.path.normpath(os.path.join(root, rel))
    if os.path.realpath(target) != target or os.path.islink(target):
        return "", "a link now sits on the way to it, so I will not follow it"
    return target, ""


def task_undo_one(data_dir: str, key: str, path: str, allowed_roots,
                  force: bool = False, refuse=None) -> dict:
    """Put one changed file back as it was before the task.

    {"ok", "path", "why", "did"} - did is restored / removed. Refuses with a
    reason when the copy was not kept, the path is not one a task may touch,
    the deny rules refuse it, or the file changed since the task left it
    (force puts it back anyway, after keeping what it replaces).
    """
    man = read_task(data_dir, key)
    row = ((man or {}).get("changes") or {}).get(path)
    if row is None:
        return {"ok": False, "path": path, "why": "the task did not change it"}
    if row.get("undone"):
        return {"ok": True, "path": path, "did": "already", "why": ""}
    target, why = task_target(row, allowed_roots)
    if not target:
        return {"ok": False, "path": path, "why": why}
    if refuse is not None:
        hit = refuse(target)
        if hit:
            return {"ok": False, "path": target, "why": hit}
    before = row.get("before")
    if before is None:
        return {"ok": False, "path": target,
                "why": "no copy was kept, because "
                       + str(row.get("why") or WHY_UNSEEN)}
    if before:
        ok, why = validate_ref(before)
        if not ok:
            return {"ok": False, "path": target, "why": why}
        blob = os.path.join(_objects(data_dir), str(before).lower())
        if not os.path.exists(blob):
            return {"ok": False, "path": target, "why": WHY_GIVEN_BACK}
    now_ref = file_ref(target)
    if now_ref != str(row.get("after") or "") and not force:
        return {"ok": False, "path": target, "changed": True,
                "why": "it changed since the task left it, so I left it "
                       "alone (say force to put it back anyway)"}
    if force and now_ref:
        # the escape hatch keeps what it replaces, so force is undoable too
        try:
            snapshot(data_dir, target, root=str(row.get("root") or ""))
        except Exception:                 # noqa: BLE001 - never block it
            pass
    if before:
        with open(os.path.join(_objects(data_dir), str(before).lower()),
                  "rb") as f:
            body = f.read()
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        if os.path.realpath(parent) != parent:
            return {"ok": False, "path": target,
                    "why": "a link now sits on the way to it, so I will "
                           "not follow it"}
        _atomic_write(target, body)
        did = "restored"
    else:
        try:
            os.unlink(target)
        except FileNotFoundError:
            pass
        did = "removed"
    man = read_task(data_dir, key) or man
    man["changes"][path]["undone"] = int(time.time())
    _write_task(data_dir, man)
    return {"ok": True, "path": target, "did": did, "why": ""}
