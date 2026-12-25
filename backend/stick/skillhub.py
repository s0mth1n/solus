"""A skills hub: a catalogue you can search, and an install that lands a draft.

PORTED FOR ROW 68 (12-17). Read at their HEAD, file by file:
  - Hermes, NousResearch/hermes-agent: tools/skills_hub.py (536 lines),
    tools/skills_hub_install.py (366), tools/skills_hub_models.py (340),
    tools/skills_guard.py (1245), hermes_cli/skills_hub.py (1814). Their hub is
    a set of named sources searched as one catalogue, each result carrying a
    trust level (builtin/trusted/community/local); an install is staged in
    quarantine, scanned, given a verdict, and only then written, with a lock
    file recording source, identifier, bundle hash and revision so an update can
    be checked against upstream.
  - NullClaw, nullclaw/nullclaw: src/skills.zig (6209 lines;
    installSkillsFromWellKnownIndex at 1355, verifyWebSkillDigest at 1136). Their
    catalogue is ONE document at a fixed URL with a $schema and a per-entry
    digest ("sha256:<hex>"); the entry's URL is resolved against the index, must
    be https, and the downloaded BYTES are verified against the digest before
    anything is written.
  - OpenClaw, openclaw/openclaw: src/gateway/server-methods/skills-install.ts
    (134 lines). An install is a gateway method taking source/slug/version/force
    and refusing with a typed trust error; the package comes from their ClawHub
    registry.

WHAT THEY DO DIFFERENTLY, which is the part worth having:
  - None of the three stops at a draft. Hermes writes into the skills dir once
    the scan verdict allows it (should_allow_install takes a force flag),
    NullClaw writes when the digest matches, OpenClaw installs into the
    workspace on request. Ours lands as a DRAFT the owner approves, through the
    same pipeline the URL import runs. A hub that writes into the live catalog
    is a remote prompt injection with a search box.
  - Only NullClaw checks the content against a claim (the sha256 in the index).
    Hermes' content_hash is a cache and update key, not a check against
    anything, and none of the three checks a signature. We take NullClaw's
    digest and do not claim more than it gives: integrity, not authorship.
  - Hermes and OpenClaw both fetch a URL a result names. We require the entry's
    URL to be https AND on the index's own host, because the catalogue is data
    and a catalogue entry is the cheapest place to hide a redirect.

THE CATALOGUE IS DATA. Nothing in it is executed; every field is coerced and
capped; a malformed entry is skipped and counted, never repaired; and the
document's shape ($schema, a skills list) is checked before any entry is used.
The index is fetched through the same 20 KB cap as a skill file, so a catalogue
is a list of a hundred-odd guides rather than a marketplace dump - if that is
ever the limit, the cap moves in skillimport, not here.
"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit

from . import skillimport, skillprovenance

# The document we know how to read. A different schema is refused rather than
# guessed at: an unknown shape is a shape whose fields we would be inventing.
SCHEMA = "stick-skill-index/1"

_NAME = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_ENTRIES = 500
MAX_FIELD = 200
MAX_TAGS = 8


def _entry(raw: dict, index_host: str) -> dict | None:
    """One catalogue entry, or None when it is not one we will act on."""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip().lower()
    if not _NAME.match(name):
        return None
    digest = str(raw.get("digest") or "").strip().lower()
    if not _DIGEST.match(digest):
        return None
    url = str(raw.get("url") or "").strip()
    if len(url) > 300:
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        return None
    # THE HOST CHECK. A catalogue entry may not point the fetcher at another
    # host: the index is data, and data does not choose where we connect.
    if parts.netloc.lower() != index_host.lower():
        return None
    tags = raw.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    tags = [str(t)[:24] for t in tags if isinstance(t, (str, int))][:MAX_TAGS]
    return {"name": name,
            "description": str(raw.get("description") or "").strip()[:MAX_FIELD],
            "url": url,
            "digest": digest,
            "tags": tags}


def parse_index(text: str, index_url: str) -> tuple[list[dict], int]:
    """(entries, skipped) from a catalogue document. Raises on the document."""
    host = urlsplit(index_url).netloc
    try:
        doc = json.loads(text)
    except (ValueError, TypeError):
        raise skillimport._bad("the index is not JSON")
    if not isinstance(doc, dict):
        raise skillimport._bad("the index is not an object")
    if doc.get("$schema") != SCHEMA:
        raise skillimport._bad(f"the index is not a {SCHEMA} document")
    raw = doc.get("skills")
    if not isinstance(raw, list):
        raise skillimport._bad("the index has no skills list")
    entries, skipped = [], 0
    for item in raw[:MAX_ENTRIES]:
        e = _entry(item, host)
        if e is None:
            skipped += 1
            continue
        entries.append(e)
    return entries, skipped


_INDEX_TYPES = tuple(skillimport._TEXT_TYPES) + ("application/json",)


async def _fetch(url: str, types=_INDEX_TYPES) -> bytes:
    """The bytes at url, through the DECLARED EGRESS CLIENT.

    stick/egress.py is the one place a request leaves this app: it judges every
    address (and every redirect hop) before the socket opens, pins the judged
    address into the transport, and writes the durable record. A hub that
    reached the network on its own path would be the second door on the same
    house - the shape of every defect found on 12-17 - so the fetch is this
    call and nothing else. skillimport keeps its own sender for the URL import
    path; the hub does not use it.
    """
    from . import egress
    resp = await egress.guarded_get(url, timeout=20)
    if resp.status_code != 200:
        raise skillimport._bad(f"the host answered {resp.status_code}", 502)
    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype not in types:
        raise skillimport._bad("that is not a text file")
    body = b""
    async for chunk in resp.aiter_bytes():
        body += chunk
        if len(body) > skillimport.MAX_BYTES:
            raise skillimport._bad(
                f"file is over {skillimport.MAX_BYTES // 1000} KB")
    return body


async def fetch_index(index_url: str) -> tuple[list[dict], int]:
    """The catalogue at index_url, parsed. https, SSRF-safe, size-capped."""
    skillimport.check_url(index_url)
    raw = await _fetch(index_url)
    return parse_index(skillimport.decode_text(raw), index_url)


def search(entries: list[dict], query: str, limit: int = 20) -> list[dict]:
    """Entries whose name, description or tags contain every word of query."""
    words = [w for w in re.split(r"\s+", (query or "").lower().strip()) if w]
    hits = []
    for e in entries:
        hay = " ".join([e["name"], e["description"], " ".join(e["tags"])]).lower()
        if all(w in hay for w in words):
            hits.append(e)
    return hits[:limit]


def describe(e: dict) -> str:
    """One line a person or a model can read: name, what it does, its source."""
    tags = f" [{', '.join(e['tags'])}]" if e["tags"] else ""
    return f"{e['name']}{tags}: {e['description'][:120]}"


async def install(data_dir: str, entry: dict, index_url: str) -> dict:
    """Fetch one catalogue entry, check its digest, and land it as a draft.

    The draft goes through skillimport.save_draft, which is the same lock, the
    same name and dedupe refusals and the same checks a URL import gets; the
    only thing the hub adds is the digest and where the URL came from.
    """
    host = urlsplit(index_url).netloc
    parts = urlsplit(entry["url"])
    if parts.scheme != "https" or parts.netloc.lower() != host.lower():
        raise skillimport._bad("that entry points at another host; not fetching it")
    raw = await _fetch(entry["url"], types=skillimport._TEXT_TYPES)
    got = "sha256:" + hashlib.sha256(raw).hexdigest()
    if got != entry["digest"]:
        raise skillimport._bad(
            "the file does not match the digest the index gave for it "
            f"(expected {entry['digest'][:19]}..., got {got[:19]}...)")
    text = skillimport.decode_text(raw)
    sname, desc, body, foreign = skillimport._validate(text, entry["name"])
    origin = f"{parts.netloc}{parts.path}"[:200]
    out = skillimport.save_draft(data_dir, sname, desc, body, foreign, origin)
    # the record is what makes an update a comparison against the catalogue
    # rather than a refetch and a text diff (skillprovenance.py, from Hermes'
    # lock file). Written after the draft, under the same lock.
    skillprovenance.record(data_dir, out["name"], index_url, entry["digest"])
    return out
