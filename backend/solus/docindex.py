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
        try:
            from pypdf import PdfReader
        except ImportError:
            return []
        try:
            reader = PdfReader(str(path))
        except Exception:      # noqa: BLE001 - a broken file is no pages
            return []
        out = []
        for i, page in enumerate(reader.pages):
            try:
                out.append((i + 1, page.extract_text() or ""))
            except Exception:  # noqa: BLE001
                out.append((i + 1, ""))
        return out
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
    """One line naming the passage and where it is: document, page, text."""
    text = " ".join(str(hit.get("text") or "").split())
    if len(text) > width:
        text = text[:width].rstrip() + "..."
    return f"{hit.get('document')} page {hit.get('page')}: {text}"
