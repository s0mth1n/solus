"""What he is running, and what changed since he last looked.

The version is a release number in `VERSION` at the repo root, with the build
hash beside it. The changelog is `CHANGELOG.md`, one entry per release,
written for him rather than as commit titles. Both answers come from those
two files, never from git:

    python -m stick --version        the number, the build, the release date
    python -m stick --whats-new      the entries since he last asked

"Since he last looked" is the last release this box answered for, kept in kv
(`release_last_seen`). The first time, everything newer than the release the
data dir was created at is shown, and then the mark moves.
"""
from __future__ import annotations

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))     # repo root (backend/stick/..)
KV_SEEN = "release_last_seen"
FALLBACK = "0.0.0"


def _find(name: str) -> str:
    """The repo root first, then the package dir: a phone install has no repo
    around it and ships the two files next to the code."""
    for base in (ROOT, HERE, os.path.dirname(HERE)):
        p = os.path.join(base, name)
        if os.path.exists(p):
            return p
    return ""


def version() -> str:
    p = _find("VERSION")
    try:
        with open(p) as f:
            v = f.read().strip()
        return v or FALLBACK
    except OSError:
        return FALLBACK


def _key(v: str) -> tuple:
    """Sort by number, not by text: 1.10.0 is newer than 1.9.0."""
    parts = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in parts) if parts else (0,)


def info() -> dict:
    from . import buildinfo
    return {"version": version(), "build": buildinfo.sha()}


# ------------------------------------------------------------------ changelog
_HEAD = re.compile(r"^##\s+(?P<v>[0-9][0-9A-Za-z.\-]*)\s*(?:-\s*(?P<d>.+))?$")
_SECTION = re.compile(r"^\*\*(?P<name>[^*]+)\*\*\s*$")


def entries() -> list[dict]:
    """Every release in the changelog, newest first, as
    {version, date, sections: {name: [line, ...]}}."""
    p = _find("CHANGELOG.md")
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out, cur, section = [], None, None
    for line in lines:
        m = _HEAD.match(line.strip())
        if m:
            cur = {"version": m.group("v").strip(),
                   "date": (m.group("d") or "").strip(), "sections": {}}
            out.append(cur)
            section = None
            continue
        if cur is None:
            continue
        sm = _SECTION.match(line.strip())
        if sm:
            section = sm.group("name").strip().lower()
            cur["sections"].setdefault(section, [])
            continue
        t = line.strip()
        if t.startswith("- ") and section:
            cur["sections"][section].append(t[2:].strip())
    return out


def entry(v: str) -> dict | None:
    for e in entries():
        if e["version"] == v:
            return e
    return None


def newer_than(v: str) -> list[dict]:
    """Changelog entries after version `v`, newest first."""
    k = _key(v)
    return [e for e in entries() if _key(e["version"]) > k]


def render_entry(e: dict) -> str:
    head = f"{e['version']}" + (f" ({e['date']})" if e["date"] else "")
    out = [head]
    for name, items in e["sections"].items():
        if not items:
            continue
        out.append(f"  {name}:")
        out.extend(f"    - {i}" for i in items)
    return "\n".join(out)


# ------------------------------------------------------------ what changed
def seen_version(store) -> str:
    try:
        return store.kv_get(KV_SEEN, "") or ""
    except Exception:       # noqa: BLE001
        return ""


def mark_seen(store, v: str | None = None) -> str:
    v = v or version()
    try:
        store.kv_set(KV_SEEN, v)
    except Exception:       # noqa: BLE001
        pass
    return v


def whats_new(store, *, mark: bool = False) -> dict:
    """The entries since he last looked. `mark` moves the mark, which is what
    the command does after printing: asking once is looking."""
    cur = version()
    last = seen_version(store) or "0.0.0"
    items = newer_than(last)
    if mark:
        mark_seen(store, cur)
    return {"version": cur, "build": info()["build"], "since": last,
            "entries": items}


def whats_new_text(store, *, mark: bool = False) -> str:
    w = whats_new(store, mark=mark)
    if not w["entries"]:
        return (f"solus {w['version']} ({w['build']}): nothing new since "
                f"{w['since']}.")
    head = (f"solus {w['version']} ({w['build']}), new since {w['since']}:")
    return "\n".join([head] + [render_entry(e) for e in w["entries"]])


# --------------------------------------------------------- upgrade notice
def upgrade_notice(pending: list) -> str:
    """One line, before a migration runs, saying what it will do to his
    data. Empty when nothing is pending."""
    if not pending:
        return ""
    nums = ", ".join(str(m.version) for m in pending)
    data = [m for m in pending if m.data]
    line = (f"upgrade: the store needs schema migration {nums}")
    if data:
        line += "; it changes data (" + "; ".join(m.what for m in data) + ")"
        line += " and a verified backup is taken first"
    return line + "."
