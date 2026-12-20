"""The vector half of the document index.

Row 78's residual, in its own words: the search is FTS only, so a question
that shares no word with the passage misses. This is the other half. Every
chunk gets a vector, the question is embedded the same way, and cosine
similarity finds a passage by meaning rather than by word.

THE EMBEDDER IS A SEAM, NOT A MODEL. His box has no local embedding model,
and a provider call per chunk is not something to do behind his back, so
index_chunks takes any callable ``embed(list[str]) -> list[list[float]]``.
The default shipped here is hashed character n-grams: local, no network, and
lexical. It matches a typo or a stem that FTS's porter tokenizer misses; it
does not understand a synonym. With one chunk in the index a synonym query
still comes back with that chunk, because top-k returns the nearest whatever
its score - the score is far below a near-miss's, and the vectors carry the
model label so nothing downstream can mistake them for a semantic embedder's.
Say it that way: "it ranks a synonym far below a typo", never "it refuses a
synonym". With a semantic embedder plugged in, hybrid() is the whole row: FTS
and vectors merged, one passage once, cited by page.
"""
from __future__ import annotations

import array
import math
import os
import re
import time
from . import ftsquery

DIM = 256                 # the local embedder's width
TABLE = "document_vectors"

# THE CALLER'S SEAM (main 12-17). A vector half nothing calls is a module with
# tests and no user: /docs and the documents tool ask here, this decides, and
# with nothing configured the answer is exactly the word index it was before.
# A configured name is looked up here; an unknown one is said out loud rather
# than quietly answered with trigrams.
class EmbedderUnavailable(Exception):
    """The named embedder cannot run here - no key, no network, a bad
    response - and the caller answers from the word index instead of failing
    the question. The seam must never make the product depend on a provider
    to keep working."""


def _registry() -> dict:
    """The embedders this build can use. Provider-backed ones register in
    EMBEDDERS when they exist; until then only the local default is named."""
    return EMBEDDERS


def configured(cfg) -> str:
    """The embedder the owner configured, or "" for the word index."""
    return str(getattr(cfg, "doc_vectors_embedder", "") or "").strip()


def status(cfg) -> str:
    """One line for "is the vector half on?", said as it is."""
    name = configured(cfg)
    if not name:
        return ("The vector half is not configured, so answers come from the "
                "word index: a question that shares no word with a passage "
                "will miss it.")
    if name not in _registry():
        return (f"The vector half is configured as {name!r} and this build has "
                "no embedder by that name, so answers come from the word "
                "index.")
    if name == "gemini-text-embedding-004" \
            and not str(os.environ.get(EMBED_KEY_ENV) or "").strip():
        return (f"The vector half is configured as {name!r} and "
                f"{EMBED_KEY_ENV} is not set here, so answers come from the "
                "word index until it is.")
    return (f"The vector half is on with {name!r}: answers merge the word "
            "index and the vectors.")


def retrieve(store, cfg, query: str, k: int = 5) -> list[dict]:
    """The passages for a question: the word index, or both halves when an
    embedder is configured. One place decides, so no caller can drift."""
    name = configured(cfg)
    if not name or name not in _registry():
        return list(store.search_documents(query, limit=k) or [])
    try:
        return hybrid(store, query, embed=_registry()[name], k=k, model=name)
    except EmbedderUnavailable:
        # THE QUESTION STILL GETS AN ANSWER: a configured embedder that
        # cannot run here is a degraded half, not a broken one
        return list(store.search_documents(query, limit=k) or [])


def _ensure(store) -> None:
    store.db.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE} ("
        " chunk_id INTEGER PRIMARY KEY,"
        " document TEXT NOT NULL,"
        " model TEXT NOT NULL,"
        " dim INTEGER NOT NULL,"
        " vec BLOB NOT NULL,"
        " ts REAL NOT NULL)")
    store.db.commit()


def _pack(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack(blob: bytes) -> array.array:
    out = array.array("f")
    out.frombytes(blob)
    return out


def _norm(vec) -> float:
    return math.sqrt(sum(float(x) * float(x) for x in vec)) or 1.0


def hashed_embedder(texts: list[str], dim: int = DIM) -> list[list[float]]:
    """The local default: character trigrams hashed into a fixed width.

    No model, no network, deterministic across runs. It is lexical - "refund"
    and "money back" share no n-gram - and it is labelled that way wherever
    the result is shown, because a vector search that quietly is a spelling
    match is worse than a plain one."""
    out = []
    for text in texts:
        vec = [0.0] * dim
        body = " " + " ".join(re.findall(r"[a-z0-9]+", (text or "").lower())) + " "
        for i in range(len(body) - 2):
            tri = body[i:i + 3]
            h = _stable_hash(tri)
            vec[h % dim] += 1.0
        n = _norm(vec)
        out.append([v / n for v in vec])
    return out


# the names a config may use, and the callable behind each
# ---- a named, free, provider-backed embedder (12-17) -------------------
#
# WHAT IT COSTS: nothing. Google's embedding model has a free tier and needs
# no card.
# WHAT IT NEEDS: GEMINI_API_KEY, the same key the Gemini chat provider
# already uses (providerenv.py 22), so a box that can already talk to Gemini
# can embed without a new account.
# WHAT IT DOES WITH NO KEY: raises EmbedderUnavailable, and retrieve() answers
# from the word index exactly as it does today - the seam is a seam, not a
# dependency.
EMBED_KEY_ENV = "GEMINI_API_KEY"
GEMINI_EMBED_MODEL = "text-embedding-004"
GEMINI_EMBED_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
                    + GEMINI_EMBED_MODEL + ":batchEmbedContents")


def gemini_embedder(texts: list[str]) -> list[list[float]]:
    """One HTTP call for the whole batch, vectors in the order asked."""
    key = str(os.environ.get(EMBED_KEY_ENV) or "").strip()
    if not key:
        raise EmbedderUnavailable(f"no {EMBED_KEY_ENV} in the environment")
    import httpx
    body = {"requests": [{"model": "models/" + GEMINI_EMBED_MODEL,
                          "content": {"parts": [{"text": t}]}}
                         for t in texts]}
    try:
        with httpx.Client(timeout=20) as c:
            r = c.post(GEMINI_EMBED_URL, params={"key": key}, json=body)
            r.raise_for_status()
            data = r.json()
    except Exception as e:                      # noqa: BLE001 - the seam
        raise EmbedderUnavailable(f"the embedder call failed: "
                                  f"{type(e).__name__}") from e
    vecs = [list(e.get("values") or []) for e in (data.get("embeddings") or [])]
    if len(vecs) != len(texts) or not all(vecs):
        raise EmbedderUnavailable("the response did not carry one vector per "
                                  "text")
    return vecs


EMBEDDERS = {"hashed-trigrams": hashed_embedder,
             "gemini-text-embedding-004": gemini_embedder}


def _stable_hash(s: str) -> int:
    """A hash that is the same in every process: Python's str hash is salted
    per run, so an index built in one run would not match a query in the
    next."""
    h = 2166136261
    for ch in s.encode("utf-8"):
        h = (h ^ ch) * 16777619 & 0xFFFFFFFF
    return h


def index_chunks(store, embed=None, model: str = "hashed-trigrams",
                 batch: int = 64, limit: int | None = None) -> dict:
    """Embed every chunk that has no vector yet. Incremental: a second run
    indexes only what arrived since, so sending a new file does not re-embed
    the library."""
    _ensure(store)
    embed = embed or hashed_embedder
    rows = store.db.execute(
        f"SELECT c.id, c.document, c.text FROM document_chunks c "
        f"LEFT JOIN {TABLE} v ON v.chunk_id=c.id AND v.model=? "
        "WHERE v.chunk_id IS NULL ORDER BY c.id"
        + (f" LIMIT {int(limit)}" if limit else ""), (model,)).fetchall()
    done = 0
    for i in range(0, len(rows), max(1, int(batch))):
        part = rows[i:i + max(1, int(batch))]
        vecs = embed([r["text"] for r in part])
        if len(vecs) != len(part):
            raise ValueError(
                f"the embedder returned {len(vecs)} vectors for "
                f"{len(part)} chunks")
        for row, vec in zip(part, vecs):
            _put(store, int(row["id"]), str(row["document"]), model, vec)
            done += 1
        store.db.commit()
    return {"ok": True, "indexed": done, "model": model,
            "left": max(0, len(rows) - done)}


def _model_dim(store, model: str) -> int | None:
    """The width this model's vectors already have in the store, if any."""
    row = store.db.execute(
        f"SELECT dim FROM {TABLE} WHERE model=? LIMIT 1", (model,)).fetchone()
    return int(row["dim"]) if row else None


def _put(store, chunk_id: int, document: str, model: str, vec) -> None:
    vec = [float(x) for x in vec]
    if not vec:
        raise ValueError("an embedder returned an empty vector")
    # A SHAPE THE READ CANNOT USE IS REFUSED AT THE WRITE (main 12-17): a
    # count mismatch was caught, a width mismatch was not - 2-number vectors
    # written into a 64-dim store are stored happily and then skipped by every
    # search, so the index looks built and answers nothing. Search failing
    # closed is not enough; the write is where the two numbers can be named.
    want = _model_dim(store, model)
    if want is not None and want != len(vec):
        raise ValueError(
            f"the embedder returned {len(vec)}-number vectors and the "
            f"{model!r} index holds {want}-number vectors: one model, one "
            "width")
    store.db.execute(
        f"INSERT OR REPLACE INTO {TABLE}"
        " (chunk_id, document, model, dim, vec, ts) VALUES (?,?,?,?,?,?)",
        (chunk_id, document, model, len(vec), _pack(vec), time.time()))


def search(store, query: str, embed=None, k: int = 5,
           model: str = "hashed-trigrams") -> list[dict]:
    """The passages closest to the question by vector, with page and text in
    the same shape store.search_documents returns."""
    _ensure(store)
    embed = embed or hashed_embedder
    qv = [float(x) for x in (embed([query]) or [[]])[0]]
    if not qv:
        return []
    qn = _norm(qv)
    rows = store.db.execute(
        f"SELECT v.chunk_id, v.vec, v.dim, c.document, c.page, c.text "
        f"FROM {TABLE} v JOIN document_chunks c ON c.id=v.chunk_id "
        "WHERE v.model=?", (model,)).fetchall()
    scored = []
    for r in rows:
        vec = _unpack(r["vec"])
        if len(vec) != len(qv):
            # a vector from a different embedder is not comparable; skip it
            # rather than score a truncated dot product
            continue
        dot = sum(a * float(b) for a, b in zip(qv, vec))
        if dot <= 0:
            continue
        scored.append((dot / (qn * _norm(vec)), r))
    scored.sort(key=lambda x: (-x[0], x[1]["chunk_id"]))
    return [{"document": r["document"], "page": int(r["page"]),
             "text": r["text"], "score": round(s, 6),
             "chunk_id": int(r["chunk_id"]), "how": "vector"}
            for s, r in scored[:max(1, int(k))]]


def hybrid(store, query: str, embed=None, k: int = 5,
           model: str = "hashed-trigrams") -> list[dict]:
    """FTS and vectors, one passage once.

    Reciprocal rank fusion, the same shape the chunk id tiebreak gives the FTS
    half: a passage found by both halves outranks one found by either, and a
    passage found by neither is absent. A question that shares no word with
    the text is the case the vector half exists for, and it comes back here
    with the page it is on."""
    fts = store.search_documents(query, limit=max(int(k) * 2, 10))
    vec = search(store, query, embed=embed, k=max(int(k) * 2, 10), model=model)
    fused: dict = {}
    for hits, weight in ((fts, 1.0), (vec, 1.0)):
        for rank, hit in enumerate(hits):
            cid = hit.get("chunk_id")
            if cid is None:
                key = (hit.get("document"), hit.get("page"),
                       str(hit.get("text"))[:80])
            else:
                key = ("id", int(cid))
            slot = fused.setdefault(key, {"document": hit.get("document"),
                                          "page": hit.get("page"),
                                          "text": hit.get("text"),
                                          "superseded_by":
                                              hit.get("superseded_by"),
                                          "score": 0.0, "how": []})
            slot["score"] += weight / (60.0 + rank)
            slot["how"].append(hit.get("how") or "fts")
    out = sorted(fused.values(), key=lambda h: -h["score"])[:max(1, int(k))]
    # a superseded copy is ranked after the one that replaced it (12-19)
    out.sort(key=lambda h: bool(h.get("superseded_by")))
    for hit in out:
        hit["how"] = "+".join(sorted(set(hit["how"])))
        hit["score"] = round(hit["score"], 6)
    return out


# ---- the recall index (row 22) -------------------------------------------
#
# WHAT THE AGENT HOLDS, IN ONE PLACE IT CAN BE CONSULTED WITHOUT LOADING.
#
# Ported shape: goto-assistant, src/episodic.ts, commit
# 7166c9d9b3cde236a7c2aedc5ed5a72927469822 (jolks/goto-assistant). What is
# taken is the shape, not the code: a separate rebuildable index, one FTS5
# table per source with the text column indexed and every metadata column
# UNINDEXED, tokenize='porter unicode61', a watermark row per source so a
# rebuild is incremental, and search as MATCH plus ORDER BY rank. What is left
# behind: their child process and MCP transport, better-sqlite3, their two
# hard-coded sources, ISO-string time filters (this store keeps epochs) and the
# task_result/exit_code specifics. What is changed: one index over seven
# sources instead of two, scores merged by RANK POSITION rather than compared
# across tables (see search), and snippet() kept out of the prompt.
#
# THE INDEX IS A PROJECTION. Every row here is derived from a row in the
# store, the store is the truth, and throwing the whole index away and
# rebuilding it is always safe. A source that cannot be rebuilt incrementally
# says so in status() rather than pretending.

RECALL_SOURCES = ("memory", "messages", "tasks", "todos", "projects",
                  "reminders", "schedules", "people")

# Which sources are rebuilt whole instead of by id watermark. people has no
# monotonic id worth trusting (records merge into each other), so it is coarse
# on purpose and reports its lag.
RECALL_FULL_REBUILD = ("people",)


def _recall_table(src: str) -> str:
    return f"recall_{src}_fts"


def _recall_ready(store) -> None:
    """Create the index tables if they are not there yet."""
    store.db.execute(
        "CREATE TABLE IF NOT EXISTS recall_index_state ("
        "source TEXT PRIMARY KEY, last_id INTEGER NOT NULL DEFAULT 0,"
        "built_at REAL NOT NULL DEFAULT 0, indexed INTEGER NOT NULL DEFAULT 0)")
    for src in RECALL_SOURCES:
        store.db.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {_recall_table(src)} "
            "USING fts5(text, ref UNINDEXED, ts UNINDEXED, extra UNINDEXED, "
            "tokenize='porter unicode61')")
    store.db.commit()


# THE TEXT PROJECTION, ONE PER SOURCE, KEYED BY ID: the searchable words for
# a row, not the row. What is not indexed is anything that would make the
# index a second truth - statuses, flags, ids that are not the ref. Each one
# is a plain SELECT over its table with no condition of its own: which rows are
# LIVE is _recall_live_sql's answer, and this file has one answer to that
# question, not two (gate 12-18).
_RECALL_TEXT_SQL = {
    "memory": "SELECT id, text, ts, kind AS extra FROM memory",
    "messages": "SELECT id, content AS text, ts, role AS extra FROM messages",
    "tasks": ("SELECT id, title || ' ' || COALESCE(brief,'') || ' ' || "
              "COALESCE(result,'') AS text, created AS ts, 'task' AS extra "
              "FROM tasks"),
    "todos": "SELECT id, text, created AS ts, 'todo' AS extra FROM todos",
    "projects": ("SELECT id, name AS text, created AS ts, 'project' AS extra "
                 "FROM projects"),
    "reminders": ("SELECT id, text, due AS ts, 'reminder' AS extra "
                  "FROM reminders"),
    "schedules": ("SELECT id, text, next_due AS ts, 'schedule' AS extra "
                  "FROM schedules"),
    "people": ("SELECT id, name || ' ' || COALESCE(relation,'') || ' ' || "
               "COALESCE(notes,'') AS text, last_spoke AS ts, 'person' AS "
               "extra FROM people"),
}


def _recall_rows(store, src: str, missing_only: bool = False):
    """(ref, text, ts, extra) for one source, oldest first.

    THE ROWS ARE THE LIVE SET MINUS WHAT THE INDEX HOLDS (gate 12-18), not the
    ids above a watermark. An id watermark can only ever add, so a row that
    left the index could never come back: un-fire a reminder or restore a
    superseded fact and its id is at or below the watermark, so no incremental
    rebuild would read it again, and status would sit on "1 unindexed" for
    ever. The difference is the same query status uses for lag, and with it
    the state heals itself. A full rebuild (missing_only False) reads the whole
    live set, which is the same query without the second condition."""
    tbl = _recall_table(src)
    sql = (f"SELECT p.id, p.text, p.ts, p.extra FROM "
           f"({_RECALL_TEXT_SQL[src]}) p "
           f"JOIN ({_recall_live_sql(src)}) l ON l.id = p.id")
    if missing_only:
        sql += f" WHERE CAST(p.id AS TEXT) NOT IN (SELECT ref FROM {tbl})"
    sql += " ORDER BY p.id ASC"
    for r in store.db.execute(sql):
        text = " ".join(str(r["text"] or "").split())
        yield (r["id"], text, float(r["ts"] or 0), str(r["extra"] or ""))


def rebuild(store, sources=None, incremental: bool = True) -> dict:
    """Build the recall index from the store's own rows.

    Incremental by id for every source that has a monotonic id; whole for the
    ones that do not (RECALL_FULL_REBUILD), which is why status() reports a lag
    rather than assuming there is none. Incremental means new rows are read by
    id and rows that are no longer live are deleted by ref: an id watermark
    alone can only ever add, and a source whose rows change state without a
    new id would keep its old copies for good. Throwing the index away is
    safe: rebuild(store, incremental=False) wipes each source first."""
    _recall_ready(store)
    wanted = tuple(sources or RECALL_SOURCES)
    done = {}
    for src in wanted:
        if src not in RECALL_SOURCES:
            raise ValueError(f"no such source: {src}")
        tbl = _recall_table(src)
        if incremental:
            row = store.db.execute(
                "SELECT last_id FROM recall_index_state WHERE source=?",
                (src,)).fetchone()
            last = int(row["last_id"]) if row else 0
        else:
            store.db.execute(f"DELETE FROM {tbl}")
            store.db.execute(
                "DELETE FROM recall_index_state WHERE source=?", (src,))
            last = 0
        n = 0
        for ref, text, ts, extra in _recall_rows(
                store, src, missing_only=incremental):
            if not str(text).strip():
                continue
            store.db.execute(
                f"INSERT INTO {tbl}(text, ref, ts, extra) VALUES (?,?,?,?)",
                (text, str(ref), str(ts), str(extra)))
            n += 1
            last = max(last, int(ref))
        # A ROW THAT STOPPED BEING LIVE HAS TO LEAVE (gate 12-18). One query
        # per source, and it is the only way the index follows a state change
        # that carries no new id: a reminder that fired, a fact he superseded,
        # a todo he deleted. Without it the rows query never looks at those
        # rows again and they stay in the index for good.
        store.db.execute(
            f"DELETE FROM {tbl} WHERE ref NOT IN "
            f"(SELECT CAST(id AS TEXT) FROM ({_recall_live_sql(src)}))")
        # indexed is what the TABLE holds, not what this run inserted: an
        # incremental build adds a row or two and the rest were already there
        total = int(store.db.execute(
            f"SELECT count(*) FROM {tbl}").fetchone()[0])
        store.db.execute(
            "INSERT INTO recall_index_state(source, last_id, built_at, indexed)"
            " VALUES (?,?,?,?) ON CONFLICT(source) DO UPDATE SET "
            "last_id=excluded.last_id, built_at=excluded.built_at, "
            "indexed=excluded.indexed",
            (src, last, time.time(), total))
        done[src] = n
    store.db.commit()
    return done


# THE LIVE SET, ONE DEFINITION PER SOURCE (gate 12-18). This is the only place
# that answers "which rows are live": the insert reads its rows THROUGH this
# (a join, in _recall_rows), status reads it for live and lag, and the delete
# pass reads it for what to drop. It is not a second copy of a condition kept
# somewhere else - that was the gate's finding, and the fix is the join, not
# the promise. The index is a projection of what is live, not a log of
# everything that has ever been. Reminders is the source that showed why: a
# reminder that fires after a build produces no new id, so a watermark alone
# would keep the row for ever, and a year of fired reminders would stay in the
# index while status called it current. The text guards mirror what the
# projection would store, so a row the index cannot hold is not counted as
# missing either.
_RECALL_LIVE_SQL = {
    "memory": "SELECT id FROM memory WHERE superseded_by IS NULL AND "
              "TRIM(COALESCE(text,'')) <> ''",
    "messages": "SELECT id FROM messages WHERE "
                "TRIM(COALESCE(content,'')) <> ''",
    "tasks": "SELECT id FROM tasks WHERE TRIM(COALESCE(title,'') || ' ' || "
             "COALESCE(brief,'') || ' ' || COALESCE(result,'')) <> ''",
    "todos": "SELECT id FROM todos WHERE TRIM(COALESCE(text,'')) <> ''",
    "projects": "SELECT id FROM projects WHERE TRIM(COALESCE(name,'')) <> ''",
    "reminders": "SELECT id FROM reminders WHERE fired=0 AND "
                 "TRIM(COALESCE(text,'')) <> ''",
    "schedules": "SELECT id FROM schedules WHERE "
                 "TRIM(COALESCE(text,'')) <> ''",
    "people": "SELECT id FROM people WHERE merged_into IS NULL AND "
              "TRIM(COALESCE(name,'') || ' ' || COALESCE(relation,'') || ' ' "
              "|| COALESCE(notes,'')) <> ''",
}


def _recall_live_sql(src: str) -> str:
    return _RECALL_LIVE_SQL[src]


def _recall_live_count(store, src: str) -> int:
    try:
        return int(store.db.execute(
            f"SELECT count(*) FROM ({_recall_live_sql(src)})").fetchone()[0])
    except Exception:                  # noqa: BLE001 - a count, not state
        return 0


def _recall_drift(store, src: str) -> tuple:
    """(unindexed, orphaned): live refs the index does not hold, and indexed
    refs that are no longer live. A set comparison, so a row that quietly left
    cannot hide behind a count, and a missing ref cannot be masked by copies.

    WHAT IT DOES NOT SEE: a duplicate of a live ref. That ref is in the live set
    and in the table, so it is neither unindexed nor orphaned, and lag stays 0
    while `indexed` counts it twice. Nothing here collapses copies - a full
    rebuild does, because it wipes the table first - so a duplicate inflates
    the count and nothing else."""
    tbl = _recall_table(src)
    live = _recall_live_sql(src)
    unindexed = int(store.db.execute(
        f"SELECT count(*) FROM ({live}) l WHERE CAST(l.id AS TEXT) NOT IN "
        f"(SELECT ref FROM {tbl})").fetchone()[0])
    orphaned = int(store.db.execute(
        f"SELECT count(*) FROM {tbl} WHERE ref NOT IN "
        f"(SELECT CAST(id AS TEXT) FROM ({live}))").fetchone()[0])
    return unindexed, orphaned


def recall_status(store) -> dict:
    """What the RECALL index holds, per source, and how far behind it is.

    Named apart from status(cfg) on 12-17: both were called status, so the
    later definition shadowed the document index's one-line answer and
    /docs vectors called the recall view with a cfg it could not read -
    AttributeError on cfg.db. Two functions with one name is the same defect
    as two surfaces with one purpose: whichever is defined last wins and the
    other looks alive.

    A SOURCE THAT REBUILDS WHOLE REPORTS ITS LAG (main 12-18): coarse is fine,
    silent is not. lag is a comparison of refs both ways - what is live and
    missing from the index, and what is indexed and no longer live - so a
    source whose rows moved in either direction says so instead of answering
    from an old projection."""
    _recall_ready(store)
    out = {"sources": {}, "sources_behind": []}
    for src in RECALL_SOURCES:
        row = store.db.execute(
            "SELECT last_id, built_at, indexed FROM recall_index_state "
            "WHERE source=?", (src,)).fetchone()
        indexed = int(row["indexed"]) if row else 0
        live = _recall_live_count(store, src)
        # LAG IS A SET COMPARISON OF REFS (gate 12-18): the live refs the
        # index does not hold, plus the indexed refs that are no longer live.
        # A count against a count is satisfied by duplication - three copies
        # of one row made indexed 3 against live 1 and lag 0 - and last_id
        # against the live max said nothing about a row that left. last_id is
        # the insert watermark and nothing else.
        unindexed, orphaned = _recall_drift(store, src)
        lag = unindexed + orphaned
        out["sources"][src] = {
            "indexed": indexed, "live": live, "lag": lag,
            "unindexed": unindexed, "orphaned": orphaned,
            "mode": "whole" if src in RECALL_FULL_REBUILD else "by id",
            # last_id is the highest ref this source has ever indexed. Nothing
            # reads it to decide what to insert any more - the insert reads the
            # live-minus-indexed difference - so it is a record, not a reader.
            "last_id": int(row["last_id"]) if row else 0,
            "built_at": float(row["built_at"]) if row else 0.0,
            "stale": bool(lag),
        }
        if lag:
            out["sources_behind"].append(src)
    return out


def _same_fact(a: str, b: str) -> bool:
    """Two copies of one fact: the same text, or one stated inside the other.

    THE RULE (main 12-18): normalised text equality, or a shorter copy of at
    least four words appearing whole inside the longer one. Four words is the
    line between a fact and a word that happens to appear in a long message -
    "biscuit" in a 200-word story is not the fact "Biscuit", but "renew the
    passport before the Delhi trip" inside a task's brief is the same fact."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a.split()) <= len(b.split()) else (b, a)
    if len(short.split()) < 4:
        return False
    return f" {short} " in f" {long_} "


def _norm_text(text: str) -> str:
    """The key two copies of one fact share: case, spacing and punctuation are
    not what makes a fact different (see the dedupe rule in search)."""
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())


# WHICH COPY HE WOULD RECOGNISE when two sources hold the same words: a fact he
# told me outranks a message that mentioned it, and a task note outranks the
# task's title line.
_SOURCE_PRIORITY = {"memory": 0, "tasks": 1, "todos": 2, "projects": 3,
                    "schedule": 4, "people": 5, "messages": 6}


def search_all(store, query: str, k: int = 8, sources=None,
               per_source: int = 0) -> list[dict]:
    """One query over everything held, merged by RANK POSITION.

    BM25 SCORES ARE NOT COMPARABLE ACROSS TABLES (main 12-18): a three-word
    fact and a 400-word message do not score on the same scale, and one MATCH
    across seven tables lets whichever table has the shortest rows win. So each
    source is queried on its own, the hits come back in that source's own
    order, and the merge is reciprocal rank fusion - the same 1/(60+rank) the
    document index already uses for its two halves. No source's raw score is
    ever compared with another's.

    DEDUPE RULE: the same fact can live in memory and in a task note. Hits
    whose normalised text is the same fact (see _same_fact) collapse to one
    line. The copy that wins is the one whose source ranks first in
    _SOURCE_PRIORITY, and among copies from the same source the one that ranked
    higher there; the rest are recorded under "also". Scores add, so a fact
    found in two sources still outranks one found in one."""
    _recall_ready(store)
    words = [w for w in re.findall(r"\w+", query or "") if len(w) > 1]
    if not words:
        return []
    fts_q = ftsquery.join(words)
    wanted = tuple(sources or RECALL_SOURCES)
    per_source = per_source or max(3, int(k))
    fused: dict = {}
    for src in wanted:
        if src not in RECALL_SOURCES:
            continue
        tbl = _recall_table(src)
        try:
            rows = store.db.execute(
                f"SELECT text, ref, ts, extra, bm25({tbl}) AS b FROM {tbl} "
                f"WHERE {tbl} MATCH ? ORDER BY b LIMIT ?",
                (fts_q, per_source)).fetchall()
        except Exception:              # noqa: BLE001 - one source, not all
            continue
        for rank, r in enumerate(rows):
            key = _norm_text(r["text"])
            if not key:
                continue
            gain = 1.0 / (60.0 + rank)
            slot = None
            for existing in fused.values():
                if _same_fact(key, existing["_key"]):
                    slot = existing
                    break
            if slot is None:
                fused[key] = {"source": src, "ref": str(r["ref"]),
                              "text": str(r["text"]),
                              "ts": float(r["ts"] or 0),
                              "extra": str(r["extra"] or ""),
                              "score": gain, "also": [], "_key": key,
                              "_rank": rank}
            else:
                slot["score"] += gain
                # THE RULE IN THE DOCSTRING, IN THE CODE (gate 12-18): the
                # winner is the copy whose source ranks first in
                # _SOURCE_PRIORITY, and among equals the one that ranked
                # higher in its own source. It used to be whichever source the
                # loop reached first, which is RECALL_SOURCES order - messages
                # won against tasks, the opposite of the rule.
                if (_SOURCE_PRIORITY.get(src, 99), rank) < (
                        _SOURCE_PRIORITY.get(slot["source"], 99),
                        slot.get("_rank", 99)):
                    slot["also"].append(f"{slot['source']}:{slot['ref']}")
                    slot.update({"source": src, "ref": str(r["ref"]),
                                 "text": str(r["text"]),
                                 "ts": float(r["ts"] or 0),
                                 "extra": str(r["extra"] or ""),
                                 "_rank": rank})
                else:
                    slot["also"].append(f"{src}:{r['ref']}")
    out = sorted(fused.values(), key=lambda h: -h["score"])[:max(1, int(k))]
    # a superseded copy is ranked after the one that replaced it (12-19)
    out.sort(key=lambda h: bool(h.get("superseded_by")))
    for hit in out:
        hit["score"] = round(hit["score"], 6)
        hit.pop("_key", None)
        hit.pop("_rank", None)
    return out


def _main(argv=None) -> int:
    """python3 -m solus.index rebuild|status [--source NAME] [--full]

    The index is a projection of the store, so the two things to do with it are
    rebuild it and ask how far behind it is."""
    import argparse
    import json
    import os
    ap = argparse.ArgumentParser(prog="python3 -m solus.index")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rb = sub.add_parser("rebuild",
                        help="rebuild the recall index from the store")
    rb.add_argument("--source", action="append", default=None)
    rb.add_argument("--full", action="store_true",
                    help="wipe each source first instead of going by id")
    sub.add_parser("status", help="what the index holds, and how far behind")
    args = ap.parse_args(argv)
    from .config import load
    from .dirlock import StoreBusy
    from .store import Store
    cfg = load(os.environ.get("SOLUS_CONFIG") or None)
    # `status` only reads the index; `rebuild` writes it. A read-only open
    # cannot take the live agent's WAL, and a rebuild is refused by the
    # directory claim with a sentence rather than quietly taking it (12-19).
    try:
        store = Store(cfg.data_dir, read_only=(args.cmd == "status"))
    except StoreBusy as e:
        print("index: " + str(e))
        return 2
    try:
        if args.cmd == "rebuild":
            print(json.dumps(rebuild(store, args.source,
                                     incremental=not args.full), indent=2))
        else:
            print(json.dumps(status(store), indent=2))
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
