"""What a hub install came from, kept so an update can be a comparison.

PORTED FROM HERMES, tools/skills_hub_install.py (18,228 bytes, read whole
12-17): an install is recorded in a lock file carrying the source, the
identifier, a content hash and a revision, and check_for_skill_updates compares
that record against upstream rather than trusting the installed copy.

WHAT STICK HAD, and why this exists: curator._write records `origin:` - the URL
a guide came from - and skillimport.update_skill re-fetches that URL and diffs
the text. That answers "did the file change", but not "is the catalogue offering
something else now", because the digest the catalogue promised at install time
was never kept. A hub whose installs cannot be checked against the index that
sold them is a hub you have to re-read by hand.

WHAT IS KEPT, per skill name, in <data_dir>/skills/hub.json:
  index   the catalogue URL it came from
  digest  the sha256 the catalogue promised, which the bytes matched
  at      when it was installed (ISO 8601, UTC)

The file is DATA about installs, never instructions, and it is written under the
same lock as the skill it describes (curator.writing), so a record and a draft
cannot land out of step.
"""
from __future__ import annotations

import json
import os
import time

from . import curator

NAME = "hub.json"


def _path(data_dir: str) -> str:
    return os.path.join(data_dir, "skills", NAME)


def entries(data_dir: str) -> dict:
    """{name: {index, digest, at}} - empty when nothing came from a hub."""
    try:
        with open(_path(data_dir), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    return {k: v for k, v in doc.items() if isinstance(v, dict)}


def record(data_dir: str, name: str, index_url: str, digest: str) -> None:
    """Remember where this skill came from. Under the curator's lock."""
    with curator.writing(data_dir, f"the provenance of {name}"):
        doc = entries(data_dir)
        doc[name] = {"index": index_url, "digest": digest,
                     "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        os.makedirs(os.path.dirname(_path(data_dir)), exist_ok=True)
        tmp = _path(data_dir) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
        os.replace(tmp, _path(data_dir))


def forget(data_dir: str, name: str) -> None:
    """Drop the record when the skill is gone, so a new guide under the same
    name is not credited with an old install's provenance."""
    with curator.writing(data_dir, f"the provenance of {name}"):
        forget_locked(data_dir, name)


def forget_locked(data_dir: str, name: str) -> None:
    """The same, for a caller that already holds the curator's lock
    (curator._delete), where taking it again would be a second flock."""
    doc = entries(data_dir)
    if doc.pop(name, None) is not None:
        tmp = _path(data_dir) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
        os.replace(tmp, _path(data_dir))


def unmanaged(data_dir: str) -> list[str]:
    """Imported skills with no record, so a lost record is visible.

    THE CRASH WINDOW: the draft is written first and the record after it, so a
    kill between the two leaves an installed guide with no provenance. It is
    not silently absent from the update check - it is reported as unmanaged,
    which is what it is: the hub cannot say where it came from, so it cannot
    say whether it is stale either. (The other order would be worse: a record
    for a guide that was refused.)
    """
    out = []
    for name in curator._names(curator.approved_dir(data_dir)) \
            + curator._names(curator.drafts_dir(data_dir)):
        sk = curator.get(data_dir, name)
        if not sk or sk.get("source") != "import":
            continue
        if name not in entries(data_dir):
            out.append(name)
    return sorted(set(out))


def updates(data_dir: str, index_url: str, entries_now: list[dict]) -> list[dict]:
    """Installed skills whose catalogue digest is no longer the one recorded.

    ``entries_now`` is the catalogue as it is now (skillhub.parse_index's
    output). A skill whose name is not in the catalogue is not reported: the
    catalogue may have dropped it, which is a removal and not an update.
    """
    have = entries(data_dir)
    now = {e["name"]: e for e in entries_now}
    out = []
    for name, rec in sorted(have.items()):
        if rec.get("index") != index_url:
            continue
        e = now.get(name)
        if e is None or e["digest"] == rec.get("digest"):
            continue
        out.append({"name": name, "was": rec.get("digest"),
                    "now": e["digest"], "at": rec.get("at")})
    return out
