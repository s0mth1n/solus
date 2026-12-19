"""Every file he sent, chunked with the page it came from, so a question can
be answered with the passage and where it is.

Ported from AstrBot astrbot/core/knowledge_base (MIT): the recursive chunker
(chunking/recursive.py) and the tiebreak rules from retrieval/rank_fusion.py.
Their dense half is not here - we have no vector store, so it is absent rather
than weighted to zero - and neither are their parsers or their store; docread
reads the files and the store's own FTS5 holds the chunks.

What was kept from their chunker is the part that is easy to get wrong and
that they had already fixed: the separator ladder, recursion for a split that
is still too long, overlap bounded by the budget left after the next split,
and flushing the current chunk before adding one that would overflow.

Their chunker has no notion of a page because their citations come from the
parser. Ours is told which page it is chunking, because a citation that says
page 1 on a 40-page document is worse than no citation at all.
"""
from __future__ import annotations

import os

CHUNK_SIZE = 500          # characters, their default
CHUNK_OVERLAP = 100       # characters, their default

# their ladder, minus the Chinese punctuation we never see
SEPARATORS = ["\n\n", "\n", ". ", ", ", " ", ""]


def chunk_text(text: str, page: int = 1, chunk_size: int = CHUNK_SIZE,
               chunk_overlap: int = CHUNK_OVERLAP,
               separators: list | None = None) -> list:
    """[{text, page, idx}] for one page's text.

    Straight port of RecursiveCharacterChunker.chunk with the page carried
    through, and a plain function rather than a coroutine: chunking reads
    nothing, so there is nothing to await."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than 0")
    if chunk_overlap < 0:
        raise ValueError("chunk_overlap must be non-negative")
    if chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be less than chunk_size")
    pieces = _split(str(text or ""), chunk_size, chunk_overlap,
                    separators or SEPARATORS)
    return [{"text": p, "page": int(page), "idx": i}
            for i, p in enumerate(pieces) if p.strip()]


def _split(text: str, chunk_size: int, overlap: int, separators: list) -> list:
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]
    for separator in separators:
        if separator == "":
            return _by_character(text, chunk_size, overlap)
        if separator not in text:
            continue
        parts = [s + separator for s in text.split(separator)[:-1]]
        parts.append(text.split(separator)[-1])
        parts = [s for s in parts if s]
        if len(parts) == 1:
            continue
        out, current, current_len = [], [], 0
        for part in parts:
            if len(part) > chunk_size:
                if current:
                    out.extend(_split("".join(current), chunk_size, overlap,
                                      separators))
                    current, current_len = [], 0
                out.extend(_split(part, chunk_size, overlap, separators))
            elif current_len + len(part) > chunk_size:
                joined = "".join(current)
                out.append(joined)
                # their correction: overlap bounded by what is left after the
                # next split, so a chunk can never exceed chunk_size
                max_overlap = min(overlap, chunk_size - len(part))
                start = max(0, len(joined) - max_overlap)
                if max_overlap > 0 and start > 0:
                    tail = joined[start:]
                    current = [tail, part]
                    current_len = len(tail) + len(part)
                else:
                    current, current_len = [part], len(part)
            else:
                current.append(part)
                current_len += len(part)
        if current:
            out.append("".join(current))
        return out
    return [text]


def _by_character(text: str, chunk_size: int, overlap: int) -> list:
    out = []
    for i in range(0, len(text), chunk_size - overlap):
        end = min(i + chunk_size, len(text))
        out.append(text[i:end])
        if end == len(text):
            break
    return out


def pages_of(path: str) -> list:
    """[(page_number, text)] for a file, page by page where it has pages.

    A PDF gives one entry per page; anything else is one page, because that is
    the honest answer for a file with no pages rather than inventing them."""
    lower = str(path).lower()
    if lower.endswith(".pdf"):
        # THE INDEX IS NOT A SECOND PARSER (12-19). This walked pypdf here, in
        # the agent's own process, on the same file read_document had just
        # been handed - so the containment read_document got was undone one
        # line later by the index. It asks the same child for the pages, under
        # the same rlimits, and a file the child refuses indexes as nothing
        # rather than being opened here.
        from . import untrusted
        pages, _note = untrusted.extract_all_pages(str(path))
        return [(int(n), str(t)) for n, t in pages]
    try:
        with open(str(path), "r", encoding="utf-8", errors="replace") as f:
            return [(1, f.read())]
    except OSError:
        return []


def index_document(store, path: str, document: str = "") -> dict:
    """Chunk a file and put it in the store's index. Returns what happened."""
    name = document or os.path.basename(str(path))
    pages = pages_of(path)
    if not pages:
        return {"ok": False, "document": name, "chunks": 0,
                "error": "nothing readable in it"}
    chunks = []
    for page_no, text in pages:
        for row in chunk_text(text, page=page_no):
            row["idx"] = len(chunks)
            chunks.append(row)
    if not chunks:
        return {"ok": False, "document": name, "chunks": 0,
                "error": "nothing readable in it"}
    n = store.index_chunks(name, str(path), chunks)
    return {"ok": True, "document": name, "chunks": n,
            "pages": len(pages), "error": ""}



# ---- the file a question names (12-19) ------------------------------------
# "in the kitchen notes, when does the engineer come" was answered from every
# file, so the passage from the file he named led and the one that answered
# came second. Each passage carries its own file name, so nothing was
# misattributed - but a question aimed at one file should prefer it.
def named_documents(store, question: str) -> list:
    """The indexed documents the question names, in the order it names them.

    A name counts when the file name, or its stem when it is long enough to be
    a word rather than a fragment, appears in the question."""
    q = " ".join(str(question or "").lower().split())
    if not q:
        return []
    try:
        rows = store.db.execute(
            "SELECT DISTINCT document FROM document_chunks").fetchall()
    except Exception:      # noqa: BLE001 - no index, nothing to name
        return []
    found = []
    for r in rows:
        name = str(r["document"] or "")
        low = name.lower()
        stem = low.rsplit(".", 1)[0]
        if not low:
            continue
        if low in q:
            found.append((q.index(low), name))
        elif len(stem) >= 4 and stem in q:
            found.append((q.index(stem), name))
    found.sort()
    return [n for _at, n in found]


def passages_in(store, names: list, want: set, limit: int = 3,
                score=None) -> list:
    """The passages of these documents, ranked by how much of the question
    they carry.

    THE NAMED FILE GETS ITS OWN LOOK (12-19): prefer_named only reorders what
    retrieval already returned, so a file that ranked out was called silent
    without being read. This reads it, whatever the search said.

    ONE SCORER, NOT TWO (12-19): the ranking and the sentence about silence
    have to agree on "how much of the question is in this text", so the caller
    passes its own word function (docanswer.words, which strips punctuation
    and stop words) rather than this splitting on whitespace beside it."""
    if not names:
        return []
    marks = ",".join("?" for _ in names)
    try:
        rows = store.db.execute(
            "SELECT id AS chunk_id, document, path, page, idx, text "
            "FROM document_chunks WHERE document IN (" + marks + ") "
            "ORDER BY document, idx", tuple(names)).fetchall()
    except Exception:      # noqa: BLE001 - no index, nothing to read
        return []
    if score is None:
        def score(text):
            return len(want & {w for w in str(text or "").lower().split()})
    scored = []
    for r in rows:
        hit = dict(r)
        scored.append((score(hit.get("text") or "") if want else 0, hit))
    scored.sort(key=lambda pair: -pair[0])
    return [h for _n, h in scored[:limit]]


def prefer_named(store, question: str, rows: list) -> list:
    """The rows for a question that names a file: that file's first.

    The others are kept - a named file with nothing to say must not leave the
    question unanswered - and marked so the renderer can say they are from
    another file."""
    named = named_documents(store, question)
    if not named or not rows:
        return rows
    first = [r for r in rows if r.get("document") in named]
    rest = [r for r in rows if r.get("document") not in named]
    for r in rest:
        r["other_file"] = True
    return first + rest


def cite(hit: dict, width: int = 160) -> str:
    """One line naming the passage and where it is: document, page, text."""
    text = " ".join(str(hit.get("text") or "").split())
    if len(text) > width:
        text = text[:width].rstrip() + "..."
    mark = " [another file]" if hit.get("other_file") else ""
    return f"{hit.get('document')} page {hit.get('page')}{mark}: {text}"


# ---------------------------------------------------------------- backfill
# Measured on this box before any of these numbers were chosen, indexing
# 18.1 MB of text (400,000 lines):
#   chunks            49,875
#   time              0.98 s
#   database growth   38.2 MB, which is 2.11 MB of index per MB of text
# So time is not the constraint and space is: the bound is what the index may
# take on his disk, not how long a pass runs.
BACKFILL_TOTAL_MB = 200        # ~420 MB of index on a 5 GB box
BACKFILL_FILE_MB = 20          # the same cap an inbound file already has
BACKFILL_SECONDS = 3.0         # one slice per turn, not one pass
KV_BACKFILL = "doc_backfill"   # {"done": [...], "refused": {path: why}}


def _state(store) -> dict:
    import json as _json
    try:
        got = _json.loads(store.kv_get(KV_BACKFILL, "{}"))
    except ValueError:
        got = {}
    if not isinstance(got, dict):
        got = {}
    got.setdefault("done", [])
    got.setdefault("refused", {})
    return got


def _save_state(store, state: dict) -> None:
    import json as _json
    try:
        store.kv_set(KV_BACKFILL, _json.dumps(state))
    except Exception:      # noqa: BLE001 - bookkeeping never blocks
        pass


def _candidates(data_dir: str) -> list:
    """The files already in his folder, newest first: what he sent, which is
    what a question about a document would be about."""
    inbox = os.path.join(str(data_dir), "inbox")
    try:
        names = os.listdir(inbox)
    except OSError:
        return []
    out = []
    for n in names:
        path = os.path.join(inbox, n)
        try:
            if not os.path.isfile(path):
                continue
            out.append((os.path.getmtime(path), path))
        except OSError:
            continue
    out.sort(reverse=True)
    return [p for _m, p in out]


def backfill(store, data_dir: str, total_mb: int = BACKFILL_TOTAL_MB,
             file_mb: int = BACKFILL_FILE_MB,
             seconds: float = BACKFILL_SECONDS) -> dict:
    """Index what is already in his folder, a bounded slice at a time.

    Resumable: what has been indexed is written down after each file, so a
    pass that stops (a restart, a turn ending) continues rather than starting
    over. A file over the per-file cap, or one that would take the index past
    the total, is refused with its own reason - never skipped in silence."""
    import time as _time
    state = _state(store)
    done = set(state["done"])
    refused = state["refused"]
    out = {"indexed": 0, "chunks": 0, "refused": [], "more": False,
           "done_files": len(done), "seconds": 0.0}
    # how much of the budget is already used, from what was indexed before
    used_mb = float(state.get("used_mb") or 0.0)
    started = _time.time()
    for path in _candidates(data_dir):
        if path in done or path in refused:
            continue
        try:
            mb = os.path.getsize(path) / 1048576
        except OSError:
            continue
        if mb > file_mb:
            refused[path] = (f"{mb:.1f} MB is over the {file_mb} MB an indexed "
                             "file may be")
            out["refused"].append({"path": path, "why": refused[path]})
            continue
        if used_mb + mb > total_mb:
            out["more"] = True
            break
        got = index_document(store, path, os.path.basename(path))
        used_mb += mb
        if not got.get("ok"):
            refused[path] = got.get("error") or "nothing readable in it"
            out["refused"].append({"path": path, "why": refused[path]})
        else:
            out["indexed"] += 1
            out["chunks"] += got.get("chunks") or 0
            done.add(path)
        state["done"] = sorted(done)
        state["refused"] = refused
        state["used_mb"] = used_mb
        _save_state(store, state)
        if _time.time() - started > seconds:
            out["more"] = True
            break
    out["seconds"] = round(_time.time() - started, 2)
    out["used_mb"] = round(used_mb, 1)
    out["total_mb"] = total_mb
    return out


def backfill_summary(got: dict) -> str:
    """One line for the owner: what happened, and what is still to come."""
    bits = []
    if got.get("indexed"):
        bits.append(f"indexed {got['indexed']} files "
                    f"({got['chunks']} passages)")
    if got.get("refused"):
        bits.append(f"{len(got['refused'])} left alone")
    if got.get("more"):
        bits.append("more to do")
    if not bits:
        bits.append("nothing new to index")
    return (", ".join(bits) + f". The index is using {got.get('used_mb', 0)} "
            f"of {got.get('total_mb', BACKFILL_TOTAL_MB)} MB.")
