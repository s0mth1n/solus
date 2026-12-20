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
import re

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


def cite(hit: dict, width: int = 160) -> str:
    """One line naming the passage and where it is: document, page, text.

    A SUPERSEDED COPY SAYS SO (12-19): when he sent the correction as a second
    file, both versions are in the index, and a citation on the old one is the
    most convincing way to quote a figure he has already replaced."""
    text = " ".join(str(hit.get("text") or "").split())
    if len(text) > width:
        text = text[:width].rstrip() + "..."
    older = hit.get("superseded_by")
    mark = f" [superseded by {older}]" if older else ""
    return (f"{hit.get('document')} page {hit.get('page')}{mark}: {text}")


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
KV_BACKFILL = "doc_backfill"   # {"done": [...], "refused": {path: why},
                               #  "files": {path: [mtime, size]},
                               #  "superseded": {old_document: new_document}}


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
    got.setdefault("files", {})
    got.setdefault("superseded", {})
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
    files = state.get("files") or {}
    for path in _candidates(data_dir):
        if path in refused:
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        # A CHANGED FILE IS READ AGAIN (12-19). "done" was a set of paths, so
        # a file he sent again with one figure changed was never looked at:
        # /docs backfill said "Nothing new to index", the index kept the old
        # text, and an answer cited the number he had already corrected. The
        # size and the mtime are what say a path's contents moved.
        stamp = [float(stat.st_mtime), int(stat.st_size)]
        if path in done and files.get(path) == stamp:
            continue
        try:
            mb = stat.st_size / 1048576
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
            files[path] = stamp
            state["superseded"] = _note_supersede(
                store, os.path.basename(path), state.get("superseded") or {},
                when=stamp[0])
        state["done"] = sorted(done)
        state["refused"] = refused
        state["files"] = files
        state["used_mb"] = used_mb
        _save_state(store, state)
        if _time.time() - started > seconds:
            out["more"] = True
            break
    out["seconds"] = round(_time.time() - started, 2)
    out["used_mb"] = round(used_mb, 1)
    out["total_mb"] = total_mb
    return out


# ---- a correction sent as a second file (12-19) ---------------------------
# The same document sent again under a new name indexed twice, and both
# passages came back with nothing saying which was current - so a model could
# quote the figure he had already corrected, with a citation that checks out.
# A second file whose text is the first with a word or two changed is the same
# document corrected, and the older name is marked as superseded by the newer
# one. Nothing is deleted: the older chunks stay, they are labelled and ranked
# after the current copy.
SUPERSEDE_RATIO = 0.97      # "one word changed" measures ~0.99
SUPERSEDE_MAX_CHARS = 200_000
# A CORRECTION IS ONE CHANGE, NOT A SIMILAR DOCUMENT (12-19). The ratio alone
# could not tell them apart: two invoices from one template are 90% the shop's
# address, GSTIN, bank details and terms, so they measured 0.978 both ways and
# the older one was recorded as replacing the newer. What separates a
# correction from a sibling document is the SHAPE of the difference - one
# contiguous edit, or two, against several scattered ones - so the number of
# non-equal opcodes decides, and the direction comes from the files' mtimes
# rather than the order the scan reached them.
SUPERSEDE_MAX_EDITS = 2
# AT LEAST ONE REAL CHANGE, AND NOT IN THE LETTERHEAD (12-19). The ceiling
# alone let two identical files record one as replacing the other, and a
# single changed digit inside the GSTIN is one edit but is not a correction of
# the document. So a change counts only when it touches something that is not
# an identifier: a word, or a number short enough to be an amount rather than
# an account number.
_IDENTIFIER = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9\-/]{6,}$")
_ACCOUNT_NUMBER = re.compile(r"^\d{6,}$")


def _token_at(text: str, start: int, end: int) -> str:
    """The whole token(s) a changed stretch sits inside.

    difflib isolates the differing characters, so a changed digit in a GSTIN
    arrives as "1" against "2" and looks like an amount. Expanding to token
    boundaries is what makes the identifier recognisable as one."""
    while start > 0 and re.match(r"[A-Za-z0-9\-/]", text[start - 1]):
        start -= 1
    while end < len(text) and re.match(r"[A-Za-z0-9\-/]", text[end]):
        end += 1
    return text[start:end]


def _content_change(a_seg: str, b_seg: str) -> bool:
    """Whether this changed stretch touches the document's content rather
    than its letterhead: an amount, a date, a name - not a GSTIN, an IFSC, an
    account or invoice number."""
    for seg in (a_seg, b_seg):
        for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/]*", seg or ""):
            if _IDENTIFIER.match(tok) or _ACCOUNT_NUMBER.match(tok):
                continue
            return True
    return False


def _documents_text(store) -> dict:
    """{document: its chunks joined}, for the supersede comparison."""
    try:
        rows = store.db.execute(
            "SELECT document, text FROM document_chunks "
            "ORDER BY document, idx").fetchall()
    except Exception:       # noqa: BLE001 - bookkeeping never blocks
        return {}
    out = {}
    for r in rows:
        out.setdefault(r["document"], []).append(str(r["text"] or ""))
    return {k: " ".join(v) for k, v in out.items()}


def _documents_mtime(store) -> dict:
    """{document: the mtime of the file it was indexed from}."""
    try:
        rows = store.db.execute(
            "SELECT document, path FROM document_chunks GROUP BY document"
        ).fetchall()
    except Exception:       # noqa: BLE001 - bookkeeping never blocks
        return {}
    out = {}
    for r in rows:
        try:
            out[r["document"]] = float(os.stat(str(r["path"])).st_mtime)
        except OSError:
            continue
    return out


def _note_supersede(store, document: str, superseded: dict,
                    when: float = 0.0) -> dict:
    """Record that one copy of a document replaces another, if it does.

    A document sent again under its own name is not a supersede - the store
    replaces its chunks by name. This is the other way he sends a correction:
    a new file name, the same text with a figure changed.

    WHICH ONE IS CURRENT COMES FROM THE FILES, NOT THE SCAN (12-19): the
    scan's order is the inbox's listing order, so indexing oldest-name-first
    recorded a March invoice as replaced by a January one. The newer mtime
    wins, and the difference has to be the shape of a correction: at most
    SUPERSEDE_MAX_EDITS contiguous changes."""
    import difflib
    texts = _documents_text(store)
    mtimes = _documents_mtime(store)
    mine = texts.get(document) or ""
    if not mine or len(mine) > SUPERSEDE_MAX_CHARS:
        return superseded
    mine_at = float(when or mtimes.get(document) or 0.0)
    # a re-sent file under its own name is current again: clear anything that
    # pointed at or from it
    superseded = {k: v for k, v in superseded.items()
                  if k != document and v != document}
    for other, text in texts.items():
        if other == document or not text:
            continue
        if len(text) > SUPERSEDE_MAX_CHARS:
            continue
        if abs(len(text) - len(mine)) > max(200, len(mine) * 0.1):
            continue
        sm = difflib.SequenceMatcher(None, mine, text, autojunk=False)
        if sm.quick_ratio() < SUPERSEDE_RATIO:
            continue
        if sm.ratio() < SUPERSEDE_RATIO:
            continue
        changes = [op for op in sm.get_opcodes() if op[0] != "equal"]
        if not changes or len(changes) > SUPERSEDE_MAX_EDITS:
            continue        # identical is not a correction, and neither is a
                            # sibling document
        if not any(_content_change(_token_at(mine, op[1], op[2]),
                                   _token_at(text, op[3], op[4]))
                   for op in changes):
            continue        # the change is in the letterhead, not the content
        other_at = float(mtimes.get(other) or 0.0)
        if mine_at >= other_at:
            superseded[other] = document
        else:
            superseded[document] = other
    return superseded


def superseded_map(store) -> dict:
    """{older document: the document that replaces it}."""
    return dict(_state(store).get("superseded") or {})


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
