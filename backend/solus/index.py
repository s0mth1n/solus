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
import re
import time

DIM = 256                 # the local embedder's width
TABLE = "document_vectors"

# THE CALLER'S SEAM (main 12-17). A vector half nothing calls is a module with
# tests and no user: /docs and the documents tool ask here, this decides, and
# with nothing configured the answer is exactly the word index it was before.
# A configured name is looked up here; an unknown one is said out loud rather
# than quietly answered with trigrams.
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
    return (f"The vector half is on with {name!r}: answers merge the word "
            "index and the vectors.")


def retrieve(store, cfg, query: str, k: int = 5) -> list[dict]:
    """The passages for a question: the word index, or both halves when an
    embedder is configured. One place decides, so no caller can drift."""
    name = configured(cfg)
    if not name or name not in _registry():
        return list(store.search_documents(query, limit=k) or [])
    return hybrid(store, query, embed=_registry()[name], k=k, model=name)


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
EMBEDDERS = {"hashed-trigrams": hashed_embedder}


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
                                          "score": 0.0, "how": []})
            slot["score"] += weight / (60.0 + rank)
            slot["how"].append(hit.get("how") or "fts")
    out = sorted(fused.values(), key=lambda h: -h["score"])[:max(1, int(k))]
    for hit in out:
        hit["how"] = "+".join(sorted(set(hit["how"])))
        hit["score"] = round(hit["score"], 6)
    return out
