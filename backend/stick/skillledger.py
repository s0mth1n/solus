"""An append-only ledger of skill mutations, and an undo that refuses when
the tree has moved on.

Ported from Hermes' tools/skill_ledger.py (MIT; read at their HEAD on 12-17,
29,063 bytes, their docs page curator.md 31,323 bytes). Kept: the append-only
JSONL, one entry per mutation carrying actor, evidence and per-file sha256
manifests, file contents stored content-addressed and deduped by hash, and a
rollback that restores exactly the files one entry touched and removes the
files it created.

Changed for Stick, and why:
- A skill here is one .md file in drafts/ or learned/, not a package
  directory, so a manifest is at most two paths and the peer's tar-package
  fill has nothing to do. Paths are recorded relative to the skills root, so
  the data dir can move without stranding the ledger.
- THE ROLLBACK REFUSES WHEN THE LIVE FILES NO LONGER MATCH the entry's
  after-manifest. Hermes verifies its blobs and takes a safety capture; it
  does not check that the tree still looks like what its entry left. Without
  that check an undo silently discards an edit the ledger never recorded,
  which is the one way "undo exactly that mutation" can be false.
- Hermes bounds the ledger at 5 MB with a dedup compaction and a blob sweep
  of unreferenced files older than an hour. Here the same cap trims the
  oldest entries and sweeps blobs no remaining entry names.

TELEMETRY, NOT A GATE: appending never raises and never blocks a mutation -
a full disk costs an audit line, not the edit. The one place that fails
closed is rollback_entry: a missing blob, a changed tree, a path outside the
skills tree, or a safety capture that cannot be written means nothing is
written at all.
"""
import contextvars
import hashlib
import json
import logging
import os
import re
import time
import uuid
from contextlib import contextmanager

logger = logging.getLogger(__name__)

LEDGER_MAX_BYTES = 5 * 1024 * 1024      # the peer's default, same reason
VALID_ACTORS = ("curator", "agent", "user")
# Only these two shapes can be written by a rollback. A hand-edited ledger
# must not become a write-anywhere primitive.
_REL = re.compile(r"^(drafts|learned)/[a-z0-9][a-z0-9-]{0,63}\.md$")
_TRIM = 200 * 1024                       # keep this much of the newest tail


# WHO did it, when the caller is not a tool call. The owner acting in the app
# is "user" even though the write happens in the server process, so the API
# binds that here rather than every curator call taking an actor argument.
_actor = contextvars.ContextVar("skill_ledger_actor", default=None)


def set_actor(actor: str):
    return _actor.set(actor if actor in VALID_ACTORS else None)


def reset_actor(token) -> None:
    _actor.reset(token)


def root(data_dir: str) -> str:
    return os.path.join(data_dir, "skills")


def _ledger_dir(data_dir: str) -> str:
    return os.path.join(root(data_dir), ".ledger")


def ledger_path(data_dir: str) -> str:
    return os.path.join(_ledger_dir(data_dir), "ledger.jsonl")


def blobs_dir(data_dir: str) -> str:
    return os.path.join(_ledger_dir(data_dir), "blobs")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return _sha(f.read())
    except OSError:
        return None


def store_blob(data_dir: str, data: bytes) -> str:
    """Write *data* under its sha256. An intact blob is left alone; a corrupt
    one is replaced, so a later rollback never restores a wrong body."""
    digest = _sha(data)
    dest = os.path.join(blobs_dir(data_dir), digest)
    if read_blob(data_dir, digest) is None:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".tmp-" + uuid.uuid4().hex[:8]
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    return digest


def read_blob(data_dir: str, digest: str) -> bytes | None:
    """The blob's bytes, or None when it is missing, not a digest, or does not
    hash to its own name."""
    if not isinstance(digest, str) or len(digest) != 64 \
            or not all(c in "0123456789abcdef" for c in digest):
        return None
    try:
        with open(os.path.join(blobs_dir(data_dir), digest), "rb") as f:
            data = f.read()
    except OSError:
        return None
    return data if _sha(data) == digest else None


def _rel_paths(name: str) -> list:
    """The two paths one skill can occupy. A draft and an approved copy of the
    same name are both this skill's, so an approval records both sides."""
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", name or ""):
        return []
    return [f"drafts/{name}.md", f"learned/{name}.md"]


def snapshot(data_dir: str, name: str) -> list:
    """[{path, sha256}] for every file this skill has now, each stored as a
    blob. Missing files are simply absent from the list."""
    out = []
    for rel in _rel_paths(name):
        p = os.path.join(root(data_dir), rel)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as f:
                out.append({"path": rel, "sha256": store_blob(data_dir, f.read())})
        except OSError as e:
            raise RuntimeError(f"could not read {rel} for the ledger: {e}")
    return out


def _delta(before: list, after: list) -> tuple:
    """Drop paths whose hash is identical on both sides: a rollback only needs
    the paths the mutation actually changed."""
    b = {i["path"]: i["sha256"] for i in before}
    a = {i["path"]: i["sha256"] for i in after}
    same = {p for p, s in b.items() if a.get(p) == s}
    return ([i for i in before if i["path"] not in same],
            [i for i in after if i["path"] not in same])


def append_entry(data_dir: str, action: str, skill: str, before=None,
                 after=None, actor: str = "agent", evidence=None):
    """Append one entry; returns its id, or None when the write failed.

    Never raises: a ledger line is worth having, not worth losing an edit for.
    """
    try:
        if action != "pre-rollback":
            before, after = _delta(list(before or []), list(after or []))
        entry = {
            "id": uuid.uuid4().hex[:12],
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "actor": (actor if actor in VALID_ACTORS
                      else _actor.get() or "agent"),
            "action": action, "skill": skill, "evidence": evidence or {},
            "before": list(before or []), "after": list(after or []),
        }
        path = ledger_path(data_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        _maintain(data_dir)
        return entry["id"]
    except Exception as e:            # noqa: BLE001 - telemetry, never a gate
        logger.warning("skill ledger: could not append %s for %s (%s); the "
                       "mutation itself is unaffected", action, skill, e)
        return None


@contextmanager
def record(data_dir: str, action: str, skill: str, actor: str = "agent",
           evidence=None):
    """Record whatever the block changes about one skill.

    The before-state is taken on the way in and the after-state on the way
    out, so a caller does not have to know which files its mutation touches:
    an approval that moves a draft into learned records both sides, and a
    delete records the file it removed. Nothing is written to the ledger when
    the mutation changed nothing.
    """
    try:
        before = snapshot(data_dir, skill)
    except Exception as e:            # noqa: BLE001
        logger.warning("skill ledger: no before-state for %s (%s)", skill, e)
        before = []
    yield
    try:
        after = snapshot(data_dir, skill)
        if _delta(before, after) != ([], []):
            append_entry(data_dir, action, skill, before, after, actor=actor,
                         evidence=evidence)
    except Exception as e:            # noqa: BLE001
        logger.warning("skill ledger: no after-state for %s (%s)", skill, e)


def list_entries(data_dir: str, limit: int = 20) -> list:
    """Newest first. A malformed line is skipped rather than raising: the file
    is append-only, so one bad line cannot hide the rest."""
    out = []
    try:
        with open(ledger_path(data_dir), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    out.reverse()
    return out[:limit] if limit else out


def get_entry(data_dir: str, entry_id: str):
    if not entry_id:
        return None
    for e in list_entries(data_dir, limit=0):
        if e.get("id") == entry_id:
            return e
    return None


def _bad_paths(entry: dict):
    for section in ("before", "after"):
        for item in entry.get(section) or []:
            rel = str(item.get("path", ""))
            if not _REL.match(rel):
                return rel
    return None


def _current(data_dir: str, rel: str):
    p = os.path.join(root(data_dir), rel)
    return _sha_file(p) if os.path.isfile(p) else None


def rollback_entry(data_dir: str, entry_id: str) -> tuple:
    """Undo exactly the mutation *entry_id* recorded. Returns (ok, sentence).

    FAILS CLOSED, and this is the part that matters:
    1. every path in the entry must be a skill file under this tree;
    2. the live files must still match the entry's after-manifest - if a skill
       was edited after the entry was written, the undo would silently discard
       that edit, so it refuses instead;
    3. every before-blob must be present and hash to its own name;
    4. the current state is captured as a pre-rollback entry first, and if that
       capture cannot be written nothing is changed.
    Only then are files written or removed.
    """
    entry = get_entry(data_dir, entry_id)
    if entry is None:
        return False, f"no ledger entry with id {entry_id!r}"
    bad = _bad_paths(entry)
    if bad is not None:
        return False, f"refusing rollback: {bad!r} is not a skill file here"
    before = list(entry.get("before") or [])
    after = list(entry.get("after") or [])
    after_map = {str(i["path"]): str(i["sha256"]) for i in after}
    touched = sorted({str(i["path"]) for i in before + after})
    moved = []
    for rel in touched:
        want, got = after_map.get(rel), _current(data_dir, rel)
        if want != got:
            moved.append(f"{rel} (recorded {str(want)[:12]}, found "
                         f"{str(got)[:12] if got else 'missing'})")
    if moved:
        return False, ("refusing rollback: the skill has changed since that "
                       "entry, so undoing it would discard a later edit: "
                       + "; ".join(moved))
    blobs = {}
    for item in before:
        data = read_blob(data_dir, str(item.get("sha256", "")))
        if data is None:
            return False, (f"refusing rollback: blob {str(item.get('sha256'))[:12]} "
                           f"for {item.get('path')} is missing or corrupt; "
                           "nothing was changed")
        blobs[str(item["path"])] = data
    safety = []
    try:
        for rel in touched:
            p = os.path.join(root(data_dir), rel)
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    safety.append({"path": rel,
                                   "sha256": store_blob(data_dir, f.read())})
    except OSError as e:
        return False, (f"refusing rollback: could not capture the current "
                       f"state ({e}); nothing was changed")
    safety_id = append_entry(data_dir, "pre-rollback", entry.get("skill", "?"),
                             before=safety, after=safety,
                             evidence={"rollback_target": entry_id})
    if safety_id is None:
        return False, ("refusing rollback: the safety capture could not be "
                       "written, so nothing was changed")
    restored = removed = 0
    before_paths = {str(i["path"]) for i in before}
    for rel, data in blobs.items():
        p = os.path.join(root(data_dir), rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp-rollback"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        restored += 1
    for rel in touched:
        if rel in before_paths:
            continue
        p = os.path.join(root(data_dir), rel)
        try:
            if os.path.isfile(p):
                os.remove(p)
                removed += 1
        except OSError as e:
            logger.warning("skill ledger: could not remove %s on rollback: %s",
                           rel, e)
    append_entry(data_dir, "rollback", entry.get("skill", "?"),
                 before=safety, after=before,
                 evidence={"rollback_target": entry_id, "restored": restored,
                           "removed": removed})
    return True, (f"undid {entry.get('action')} on {entry.get('skill')} from "
                  f"{entry.get('ts')}: {restored} file(s) restored, {removed} "
                  f"removed; the undo itself is entry {safety_id} away from "
                  "being undone")


def _maintain(data_dir: str) -> None:
    """Keep the ledger under LEDGER_MAX_BYTES: rewrite the newest tail and
    sweep blobs nothing in that tail names. Best effort - a failure here is
    logged by the caller's try/except and costs nothing but disk."""
    path = ledger_path(data_dir)
    try:
        if os.path.getsize(path) <= LEDGER_MAX_BYTES:
            return
        with open(path, "rb") as f:
            tail = f.read()[-_TRIM:]
        tail = tail[tail.find(b"\n") + 1:]          # never keep a partial line
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(tail)
        os.replace(tmp, path)
        live = set(re.findall(rb"\"sha256\": \"([0-9a-f]{64})\"", tail))
        for name in os.listdir(blobs_dir(data_dir)):
            if name.encode() not in live:
                try:
                    os.remove(os.path.join(blobs_dir(data_dir), name))
                except OSError:
                    pass
    except Exception as e:            # noqa: BLE001
        logger.warning("skill ledger: maintenance failed (%s)", e)
