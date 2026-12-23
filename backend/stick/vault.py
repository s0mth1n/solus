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
import subprocess
import threading
import time

from . import gitrun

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
           aliases: list | None = None, archived: list | None = None,
           rev: int = 1) -> str:
    """The whole page text from its parts. facts are (text, src, day)
    tuples or plain strings; [[links]] inside fact text are kept.
    archived bullets sit under their own heading: history stays on the
    page, out of the live facts. rev is the page's monotonic revision:
    it lives in the frontmatter so CAS never depends on the
    filesystem's mtime resolution."""
    lines = ["---", f"id: {pid}", f"kind: {kind}", f"rev: {int(rev)}"]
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
    if archived:
        lines += ["", "## Archived", ""]
        for f in archived:
            t = " ".join(str(f).split())[:MAX_FACT]
            if t:
                lines.append(f"- {t}")
    return "\n".join(lines) + "\n"


def parse(text: str) -> dict:
    """Split a page into frontmatter and fact bullets. Tolerant: a page
    the owner edited by hand still reads."""
    out = {"id": "", "kind": "", "aliases": [], "updated": "",
           "rev": 0, "title": "", "facts": [], "links": [],
           "archived": []}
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
                elif k == "rev":
                    try:
                        out["rev"] = int(v)
                    except ValueError:
                        pass
            body = t[end + 5:]
    in_archive = False
    for ln in body.split("\n"):
        s = ln.strip()
        if s.startswith("#"):
            if s.startswith("# ") and not out["title"]:
                out["title"] = s[2:].strip()
            in_archive = "archived" in s.lower()
            continue
        m = _BULLET(s)
        if m:
            (out["archived"] if in_archive else out["facts"]).append(
                m.group(1))
            out["links"] += _LINK.findall(s)
    out["links"] = sorted(set(out["links"]))
    return out


def _BULLET(s: str):
    m = re.match(r"^[-*]\s+(.*)$", s)
    return m


def read(data_dir: str, kind: str, slug: str) -> dict | None:
    """The parsed page plus its revision, or None when the page does
    not exist. Never raises on bad bytes. The revision is the
    frontmatter rev counter (monotonic per page); a legacy page with
    no rev falls back to mtime ns so it can still be written once."""
    path = page_path(data_dir, kind, slug)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(MAX_PAGE_CHARS * 2)
    except OSError:
        return None
    p = parse(text)
    p["revision"] = p["rev"] if p["rev"] else os.stat(path).st_mtime_ns
    return p


def write(data_dir: str, kind: str, slug: str, pid: str, title: str,
          facts: list, aliases: list | None = None,
          revision: int | None = None,
          archived: list | None = None) -> dict:
    """Write a page under the single-writer lock. revision is the value
    read() returned: when the page moved on since, this is a conflict,
    not a silent overwrite. Returns the new revision and path."""
    path = page_path(data_dir, kind, slug)
    with _WRITE_LOCK:
        cur = read(data_dir, kind, slug)   # None when the page is new
        cur_rev = cur["revision"] if cur else None
        if revision is not None and cur_rev is not None \
                and cur_rev != revision:
            raise ConflictError(f"{kind}/{slug} changed since it was read")
        # the revision is a monotonic counter in the frontmatter, never
        # the mtime: two writes inside one filesystem tick still get
        # distinct revisions, so a stale writer always conflicts
        legacy = cur is not None and not cur["rev"]
        new_rev = 1 if cur is None or legacy else cur["rev"] + 1
        text = render(pid, kind, title, facts, aliases,
                      archived, rev=new_rev)[:MAX_PAGE_CHARS]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)           # atomic on the same filesystem
    return {"revision": new_rev, "path": path, "kind": kind,
            "slug": slug}


def _normf(text: str) -> str:
    """Fact text without its provenance tag, for dedupe and matching."""
    t = " ".join(str(text or "").split())
    return _TAG.sub("", t).strip().casefold()


def route(store, kind: str, text: str, ts: float | None = None) -> tuple:
    """Which page a new memory row belongs to: a known person's page when
    the fact names them, a known entity page when it names its title,
    the preferences/projects general pages for those kinds, and the
    month timeline for everything else."""
    low = " " + re.sub(r"[^a-z0-9 ]", " ", (text or "").lower()) + " "
    names, pages = store.vault_route_data()      # memoised on the store
    for orig, nm in names:
        nm = re.sub(r"[^a-z0-9 ]", " ", nm).strip()
        if nm and f" {nm} " in low:
            return "people", slugify(orig), orig
    for pkind, pslug, t in pages:
        if pkind == "people" or pslug == "general":
            continue
        t = re.sub(r"[^a-z0-9 ]", " ", t).strip()
        if t and len(t) > 2 and f" {t} " in low:
            return pkind, pslug, t
    if kind == "preference":
        return "preferences", "general", "Preferences"
    if kind == "project":
        return "projects", "general", "Projects"
    # HIS MONTH (main 12-16): the page a fact lands on was chosen by the
    # box's calendar, so at 03:00 his time a note went to yesterday's page
    from .dates import owner_day
    month = owner_day(ts or time.time())[:7]
    return "timeline", month, month


def append_fact(store, kind: str, text: str, src: int | None = None,
                ts: float | None = None) -> str:
    """Dual-write a new memory row onto its entity page (CAS, one retry).
    Returns the page slug written, or '' when the fact was already
    there or the write kept conflicting."""
    vkind, slug, title = route(store, kind, text, ts)
    from .dates import owner_day
    day = owner_day(ts or time.time())
    norm = " ".join((text or "").split()).strip()
    if not norm:
        return ""
    for _ in (1, 2):
        cur = read(store.data_dir, vkind, slug)
        facts = list(cur["facts"]) if cur else []
        archived = list(cur["archived"]) if cur else []
        if any(_normf(f) == _normf(norm) for f in facts):
            return slug                      # already on the page
        pid = (cur["id"] or slug) if cur else slug
        ttl = (cur["title"] or title) if cur else title
        try:
            w = write(store.data_dir, vkind, slug, pid, ttl,
                      facts + [(norm, src, day)],
                      cur["aliases"] if cur else [],
                      revision=cur["revision"] if cur else None,
                      archived=archived)
        except ConflictError:
            continue
        store.vault_index_upsert(vkind, slug, ttl, w["revision"])
        return slug
    return ""


def archive_fact(store, text: str) -> int:
    """Move bullets matching a retired fact into their page's Archived
    section: history stays readable, the live list stays true."""
    target = _normf(text)
    if not target:
        return 0
    n = 0
    for vkind, slug in list_pages(store.data_dir):
        for _ in (1, 2):
            cur = read(store.data_dir, vkind, slug)
            if not cur:
                break
            hits = [f for f in cur["facts"]
                    if _normf(f) == target
                    or (len(target) >= 8 and target in _normf(f))]
            if not hits:
                break
            facts = [f for f in cur["facts"] if f not in hits]
            try:
                w = write(store.data_dir, vkind, slug,
                          cur["id"] or slug, cur["title"] or slug, facts,
                          cur["aliases"], revision=cur["revision"],
                          archived=cur["archived"] + hits)
            except ConflictError:
                continue
            store.vault_index_upsert(vkind, slug, cur["title"] or slug,
                                     w["revision"])
            n += len(hits)
            break
    return n


def scrub(store, texts: list = None, words: list = None) -> int:
    """Forget support: remove bullets matching the given fact texts (or
    containing ALL the given words) from every page, live and archived
    alike. Returns bullets removed."""
    targets = {_normf(t) for t in (texts or []) if _normf(t)}
    words = [w.lower() for w in (words or []) if len(w) > 2]

    def hit(f):
        nf = _normf(f)
        return nf in targets or (words and all(w in nf for w in words))

    n = 0
    for vkind, slug in list_pages(store.data_dir):
        for _ in (1, 2):
            cur = read(store.data_dir, vkind, slug)
            if not cur:
                break
            facts = [f for f in cur["facts"] if not hit(f)]
            archived = [f for f in cur["archived"] if not hit(f)]
            if len(facts) == len(cur["facts"]) \
                    and len(archived) == len(cur["archived"]):
                break
            n += (len(cur["facts"]) - len(facts)
                  + len(cur["archived"]) - len(archived))
            try:
                w = write(store.data_dir, vkind, slug,
                          cur["id"] or slug, cur["title"] or slug, facts,
                          cur["aliases"], revision=cur["revision"],
                          archived=archived)
            except ConflictError:
                continue
            store.vault_index_upsert(vkind, slug, cur["title"] or slug,
                                     w["revision"])
            break
    return n


def page_recall(store, query: str, limit: int = 4) -> list:
    """Vault-aware recall fallback: when SQLite FTS finds nothing, a page
    whose title the query names still answers. Live bullets only, with
    the page's updated date, capped."""
    words = [w for w in re.findall(r"\w+", (query or "").lower())
             if len(w) > 2]
    if not words:
        return []
    out = []
    for pg in store.vault_index_list():
        hay = re.sub(r"[^a-z0-9 ]", " ", (pg["title"] or "").lower())
        if not any(w in hay.split() for w in words):
            continue
        cur = read(store.data_dir, pg["kind"], pg["slug"])
        if not cur:
            continue
        tag = f" [{cur['updated']}]" if cur["updated"] else ""
        out += [f + tag for f in cur["facts"][:8]]
        if len(out) >= limit:
            break
    return out[:limit]


def search(store, query: str, char_cap: int = 2400,
           content_bm25: bool = True) -> list:
    """Derived-index recall (memory rebuild step 5): name match, then
    BM25 over one porter-stemmed FTS5 index of pages, facts and raw
    messages, then one hop of each hit page's [[links]]. char_cap is
    ~600 tokens. Abstains ([]) when nothing scores: a wrong hit is
    worse than none. The index is rebuildable from the sources, so this
    never mutates anything. Idea: picoclaw's seahorse-memory hybrid
    retrieval and Basic Memory's markdown-entity search, keyword-only
    (OpenClaw's keyword fallback) - no embeddings.

    content_bm25=False is the recall-fallback mode: only pages whose
    title the query names (plus one hop) answer. Content-level BM25
    over facts and messages stays out of recall so a dropped fact or a
    stale chat line can never resurface in a prompt; it remains
    available here for the consolidator and other internal readers."""
    q = query or ""
    out, seen = [], set()
    hops = []

    def push(text, tag=""):
        t = " ".join(str(text or "").split())
        if not t or t in seen:
            return
        seen.add(t)
        out.append(t + tag)

    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
    # 1. name match: a page whose title the query names answers first
    if words:
        for pg in store.vault_index_list():
            hay = re.sub(r"[^a-z0-9 ]", " ", (pg["title"] or "").lower())
            if not any(w in hay.split() for w in words):
                continue
            cur = read(store.data_dir, pg["kind"], pg["slug"])
            if not cur:
                continue
            tag = f" [{cur['updated']}]" if cur["updated"] else ""
            for f in cur["facts"][:8]:
                push(f, tag)
            hops.append(cur)
    # 2. BM25 over the derived index (facts and raw messages too)
    from .store import StoreUnreadable
    try:
        _index_hits = store.vault_fts_search(q, 12) if content_bm25 else []
    except StoreUnreadable:
        # THE FILE LANE STILL ANSWERED, AND IT SAYS WHAT IT COULD NOT DO: an
        # index that cannot be read is not an empty vault, and a search that
        # quietly came back short is the same lie one layer down.
        _index_hits = []
        push("(the vault index could not be read just now, so this is the "
             "file lane only)", "")
    for hit in _index_hits:
        src, ref = hit["source"], hit["ref"]
        try:
            if src == "memory":
                r = store.db.execute(
                    "SELECT text, ts, status FROM memory WHERE id=? AND "
                    "superseded_by IS NULL", (int(ref),)).fetchone()
                if not r:
                    continue
                tag = ""
                if r["ts"]:
                    tag = " [%s]" % time.strftime(
                        "%Y-%m-%d", time.localtime(r["ts"]))
                push(r["text"] + (" (tentative)"
                                  if r["status"] == "tentative" else ""),
                     tag)
            elif src == "page":
                kind, _, slug = ref.partition("/")
                cur = read(store.data_dir, kind, slug)
                if not cur:
                    continue
                tag = f" [{cur['updated']}]" if cur["updated"] else ""
                for f in cur["facts"][:6]:
                    push(f, tag)
                hops.append(cur)
            else:  # message: a raw line, trimmed, dated
                r = store.db.execute(
                    "SELECT content, ts FROM messages WHERE id=?",
                    (int(ref),)).fetchone()
                if not r:
                    continue
                tag = ""
                if r["ts"]:
                    tag = " [%s]" % time.strftime(
                        "%Y-%m-%d", time.localtime(r["ts"]))
                push(str(r["content"])[:240], tag)
        except (ValueError, KeyError):
            continue
    # 3. one hop: pages the hit pages link to. A [[link]] is a bare
    # slug, so its kind comes from the index, not the linking page
    by_slug = {}
    if hops:
        for pg in store.vault_index_list():
            by_slug.setdefault(pg["slug"], pg)
    for cur in hops:
        for slug in cur["links"][:3]:
            pg = by_slug.get(slug)
            nxt = read(store.data_dir, pg["kind"], slug) if pg else None
            if not nxt:
                continue
            tag = f" [{nxt['updated']}]" if nxt["updated"] else ""
            for f in nxt["facts"][:2]:
                push(f, tag)
    # 3b. a second hop, from the pages the first hop reached (row 29). The
    # question "who does she work with" is her page's link and then that
    # page's own links; one hop answers half of it. Bounded hard - two
    # pages, one fact each - because this is the tail of the budget, not
    # the answer.
    if hops and char_cap > 1200:
        second, seen2 = [], set()
        for cur in hops:
            for slug in cur["links"][:3]:
                if slug in seen2:
                    continue
                seen2.add(slug)
                for s2, _k2, hop2 in subgraph(store.data_dir, slug, depth=1,
                                             max_pages=200):
                    if hop2 == 0 or s2 in seen2:
                        continue
                    seen2.add(s2)
                    pg2 = by_slug.get(s2)
                    deep = read(store.data_dir, pg2["kind"], s2) if pg2 else None
                    if not deep:
                        continue
                    tag = f" [{deep['updated']}]" if deep["updated"] else ""
                    for f in deep["facts"][:1]:
                        push(f, tag)
        del second
    # 4. ~600-token cap (4 chars per token), whole lines only
    res, used = [], 0
    for line in out:
        if used + len(line) > char_cap:
            break
        res.append(line)
        used += len(line)
    return res



# A page's [[links]] are one hop. A question often needs two: "who does the
# person on this page work with" is a link, then that page's own links.
# Ported from zeroclaw crates/zeroclaw-memory/src/knowledge_graph.rs
# (c8c2921d) get_subgraph: a recursive CTE that walks from a root
# BIDIRECTIONALLY, deduplicated (UNION, not UNION ALL) and capped at a
# maximum depth. The traversal is theirs; the store is ours - pages and
# their links, not a second edges table, because one owner with one SQLite
# file does not need a graph database to answer a two-hop question.
MAX_SUBGRAPH_DEPTH = 4


def subgraph(data_dir: str, slug: str, depth: int = 2,
             bidirectional: bool = True,
             max_pages: int = 400) -> list:
    """Pages reachable from `slug` within `depth` hops, nearest first.

    Returns [(slug, kind, hop)]. Depth 0 is an empty answer rather than the
    root alone, matching the peer's refusal of a zero-depth walk. The walk
    is bidirectional by default: a page that links here is as related as a
    page linked from here, which is the property the one-hop search lacks.
    """
    if depth <= 0 or not slug:
        return []
    depth = min(int(depth), MAX_SUBGRAPH_DEPTH)
    adj: dict[str, list[str]] = {}
    kinds: dict[str, str] = {}
    links_of: dict[str, list[str]] = {}
    for kind, s in list_pages(data_dir)[:max_pages]:
        pg = read(data_dir, kind, s)
        kinds[s] = kind
        links_of[s] = [x for x in ((pg or {}).get("links") or [])]
    for s, links in links_of.items():
        adj.setdefault(s, [])
        for x in links:
            adj[s].append(x)
            if bidirectional:
                adj.setdefault(x, []).append(s)
    seen = {slug: 0}
    order = [(slug, kinds.get(slug, "people"), 0)]
    frontier = [slug]
    for hop in range(1, depth + 1):
        nxt = []
        for cur in frontier:
            for nb in adj.get(cur, []):
                if nb in seen:
                    continue
                seen[nb] = hop
                order.append((nb, kinds.get(nb, "people"), hop))
                nxt.append(nb)
        if not nxt:
            break
        frontier = nxt
    return order

def sync_person(store, name: str) -> bool:
    """One people row -> its page (after people_upsert)."""
    for row in store.people_list(500):
        if row["name"].lower() == (name or "").lower():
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
            return True
    return False


# ---- git versioning (memory rebuild step 4) ----
# Every dream pass and every correction commits the vault, so the owner
# can see what changed and roll a page back (idea: nanobot gitstore).

def _git(data_dir: str, *args) -> tuple:
    """One git call against the vault repo: (returncode, stdout). Never
    raises; argv list, no shell."""
    try:
        # THE VAULT COMMITS TOO, SO ITS HOOKS DO NOT RUN (#184): the same
        # guard worktree uses, for the same reason.
        p = subprocess.run(
            gitrun.argv(args, prefix=["-C", os.path.join(data_dir, "vault")]),
            capture_output=True, text=True, timeout=15, env=gitrun.env())
        return p.returncode, (p.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def git_init(data_dir: str) -> bool:
    repo = os.path.join(data_dir, "vault")
    if os.path.isdir(os.path.join(repo, ".git")):
        return True
    os.makedirs(repo, exist_ok=True)
    rc, _ = _git(data_dir, "init", "-q")
    if rc:
        return False
    _git(data_dir, "config", "user.email", "solus@localhost")
    _git(data_dir, "config", "user.name", "solus")
    return True


def git_commit(data_dir: str, message: str) -> bool:
    """Commit the vault's current state. False when git is missing or
    nothing changed."""
    if not git_init(data_dir):
        return False
    _git(data_dir, "add", "-A")
    rc, _ = _git(data_dir, "commit", "-q", "-m",
                 " ".join(str(message).split())[:120])
    return rc == 0


def git_commit_coalesced(data_dir: str, message: str,
                         gap: float = 30.0) -> bool:
    """Corrections can land in bursts (a dream pass, a re-keyed fact):
    at most one vault commit per gap seconds, so history stays readable
    and the phone never spends the turn spawning git per row."""
    stamp = os.path.join(data_dir, ".vault-last-commit")
    try:
        if time.time() - os.stat(stamp).st_mtime < gap:
            return False
    except OSError:
        pass
    ok = git_commit(data_dir, message)
    if ok:
        try:
            with open(stamp, "w") as fh:
                fh.write(str(time.time()))
        except OSError:
            pass
    return ok


def memory_log(data_dir: str, limit: int = 20) -> list:
    """Recent vault history, one line per commit, newest first."""
    if not os.path.isdir(os.path.join(data_dir, "vault", ".git")):
        return []
    rc, out = _git(data_dir, "log", f"-{int(limit)}", "--oneline")
    return out.splitlines() if rc == 0 and out else []


def memory_restore(store, ref: str, rev: str = "HEAD~1") -> dict:
    """Restore one page from history: ref is kind/slug, rev a git
    revision (default: one commit back). The restored content goes
    through the normal page write, so it is indexed like any change."""
    parts = (ref or "").strip().strip("/").split("/")
    if len(parts) != 2:
        return {"ok": False, "why": "use /memory-restore kind/slug [rev]"}
    kind, slug = parts
    try:
        path = page_path(store.data_dir, kind, slug)
    except VaultError as e:
        return {"ok": False, "why": str(e)}
    if not git_init(store.data_dir):
        return {"ok": False, "why": "no vault history yet"}
    rev = (rev or "").strip() or "HEAD~1"
    if not re.fullmatch(r"[A-Za-z0-9_~^./-]{1,40}", rev):
        return {"ok": False, "why": "bad revision"}
    rc, _ = _git(store.data_dir, "rev-parse", "--verify",
                 rev + "^{commit}")
    if rc:
        return {"ok": False, "why": f"no such revision: {rev}"}
    rel = os.path.join(kind, slugify(slug) + ".md")
    rc, out = _git(store.data_dir, "show", f"{rev}:{rel}")
    if rc:
        return {"ok": False, "why": f"{ref} not in {rev}"}
    cur = read(store.data_dir, kind, slug)
    p = parse(out)
    w = write(store.data_dir, kind, slug, p["id"] or slug,
              p["title"] or slug, p["facts"], p["aliases"],
              revision=cur["revision"] if cur else None,
              archived=p["archived"])
    store.vault_index_upsert(kind, slugify(slug), p["title"] or slug,
                             w["revision"])
    git_commit(store.data_dir, f"restore {kind}/{slugify(slug)} from {rev}")
    return {"ok": True, "ref": f"{kind}/{slugify(slug)}", "rev": rev,
            "facts": len(p["facts"])}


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
