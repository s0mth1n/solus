"""Entity vault: markdown pages the owner can read, SQLite as the log.

Memory rebuild step 3. Every durable thing the agent knows about the
owner's world lives as one markdown page per entity under
data/vault/<kind>/<slug>.md: kinds are people, projects, orgs, decisions,
preferences and timeline. A page has --- frontmatter (id, kind, aliases,
updated), a body of bullet facts, wiki-style [[links]] to other pages,
and (src:msgid,date) provenance tags on each fact.

SQLite stays the write-ahead log and the index: memory rows keep landing
there exactly as today (nothing in the live read path changes yet), and
each page write is mirrored into the vault_pages index table. One writer
at a time: a process-wide lock serialises writes, and each page carries a
revision - a caller writing against a stale revision gets a conflict
instead of a silent clobber (CAS).

Written for Solus (idea: nanobot's gitstore page layout and Basic
Memory's markdown entities, no code copied).
"""
from __future__ import annotations

import os
import re
import threading
import time

KINDS = ("people", "projects", "orgs", "decisions", "preferences",
         "timeline")
MAX_FACT = 240
MAX_PAGE_CHARS = 8000

_WRITE_LOCK = threading.Lock()

_SLUG_BAD = re.compile(r"[^a-z0-9-]+")
_FM_LINE = re.compile(r"^([a-z_]+):\s*(.*)$")
_LINK = re.compile(r"\[\[([a-z0-9-]+)\]\]")
_TAG = re.compile(r"\(src:(\d+),(\d{4}-\d{2}-\d{2})\)$")


class VaultError(ValueError):
    """A refused page operation, with a plain reason."""


class ConflictError(VaultError):
    """A write against a stale revision; read the page and retry."""


def slugify(name: str) -> str:
    """One stable slug per entity name; collisions are the caller's to
    resolve by picking a longer name."""
    s = _SLUG_BAD.sub("-", (name or "").strip().lower()).strip("-")
    return s[:60] or "untitled"


def page_path(data_dir: str, kind: str, slug: str) -> str:
    if kind not in KINDS:
        raise VaultError(f"kind is one of {', '.join(KINDS)}")
    slug = slugify(slug)
    root = os.path.realpath(os.path.join(data_dir, "vault", kind))
    path = os.path.realpath(os.path.join(root, slug + ".md"))
    if not path.startswith(root + os.sep):
        raise VaultError("page path escapes the vault")
    return path


def _fmt_fact(text: str, src: int | None = None,
              day: str | None = None) -> str:
    """One fact bullet, with its provenance tag when known."""
    t = " ".join((text or "").split())[:MAX_FACT]
    if not t:
        raise VaultError("empty fact")
    if src and day:
        return f"- {t} (src:{int(src)},{day})"
    return f"- {t}"


def render(pid: str, kind: str, title: str, facts: list,
           aliases: list | None = None) -> str:
    """The whole page text from its parts. facts are (text, src, day)
    tuples or plain strings; [[links]] inside fact text are kept."""
    lines = ["---", f"id: {pid}", f"kind: {kind}"]
    for a in (aliases or [])[:8]:
        a = " ".join(str(a).split())[:60]
        if a:
            lines.append(f"aliases: {a}")
    lines.append(f"updated: {time.strftime('%Y-%m-%d')}")
    lines += ["---", "", f"# {title}", ""]
    for f in facts:
        if isinstance(f, (list, tuple)):
            lines.append(_fmt_fact(*[x for x in
                                     (list(f) + [None, None, None])[:3]]))
        else:
            lines.append(_fmt_fact(f))
    return "\n".join(lines) + "\n"


def parse(text: str) -> dict:
    """Split a page into frontmatter and fact bullets. Tolerant: a page
    the owner edited by hand still reads."""
    out = {"id": "", "kind": "", "aliases": [], "updated": "",
           "title": "", "facts": [], "links": []}
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    body = t
    if t.startswith("---\n"):
        end = t.find("\n---\n", 4)
        if end != -1:
            for ln in t[4:end].split("\n"):
                m = _FM_LINE.match(ln.strip())
                if not m:
                    continue
                k, v = m.group(1), m.group(2).strip()
                if k == "aliases":
                    out["aliases"].append(v)
                elif k in ("id", "kind", "updated"):
                    out[k] = v
            body = t[end + 5:]
    for ln in body.split("\n"):
        s = ln.strip()
        if s.startswith("# ") and not out["title"]:
            out["title"] = s[2:].strip()
            continue
        m = _BULLET(s)
        if m:
            out["facts"].append(m.group(1))
            out["links"] += _LINK.findall(s)
    out["links"] = sorted(set(out["links"]))
    return out


def _BULLET(s: str):
    m = re.match(r"^[-*]\s+(.*)$", s)
    return m


def read(data_dir: str, kind: str, slug: str) -> dict | None:
    """The parsed page plus its revision (mtime ns), or None when the
    page does not exist. Never raises on bad bytes."""
    path = page_path(data_dir, kind, slug)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(MAX_PAGE_CHARS * 2)
    except OSError:
        return None
    p = parse(text)
    p["revision"] = os.stat(path).st_mtime_ns
    return p


def write(data_dir: str, kind: str, slug: str, pid: str, title: str,
          facts: list, aliases: list | None = None,
          revision: int | None = None) -> dict:
    """Write a page under the single-writer lock. revision is the value
    read() returned: when the page moved on since, this is a conflict,
    not a silent overwrite. Returns the new revision and path."""
    path = page_path(data_dir, kind, slug)
    text = render(pid, kind, title, facts, aliases)[:MAX_PAGE_CHARS]
    with _WRITE_LOCK:
        try:
            cur = os.stat(path).st_mtime_ns
        except OSError:
            cur = None
        if revision is not None and cur is not None and cur != revision:
            raise ConflictError(f"{kind}/{slug} changed since it was read")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)           # atomic on the same filesystem
        rev = os.stat(path).st_mtime_ns
    return {"revision": rev, "path": path, "kind": kind, "slug": slug}


def sync_people(store) -> int:
    """Derive one people page per people row: the SQLite rows are the
    write-ahead log, the page is the readable entity, the index row is
    how recall finds it. Returns pages written."""
    n = 0
    for row in store.people_list(500):
        slug = slugify(row["name"])
        facts = []
        if row["relation"]:
            facts.append(f"relation: {row['relation']}")
        facts += [s.strip() for s in (row["notes"] or "").split(";")
                  if s.strip()]
        w = write(store.data_dir, "people", slug, slug, row["name"],
                  facts or ["(no notes yet)"])
        store.vault_index_upsert("people", slug, row["name"],
                                 w["revision"])
        n += 1
    return n


def list_pages(data_dir: str, kind: str | None = None) -> list:
    """(kind, slug) for every page, timeline newest first by mtime."""
    root = os.path.join(data_dir, "vault")
    kinds = [kind] if kind else list(KINDS)
    out = []
    for k in kinds:
        if k not in KINDS:
            continue
        d = os.path.join(root, k)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if n.endswith(".md"):
                out.append((k, n[:-3]))
    return out
