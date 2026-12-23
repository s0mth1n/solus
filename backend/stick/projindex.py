"""A cheap map of a tree, so "what is in this project" is one call.

Measured before this (row 22): answering the question meant list_files and
then read_file per file - 301 files came to 301 tool calls and 65,800
characters, 1,500 files to 1,500 calls and 190,000 characters. The tool time
was under half a second in both cases; the cost was model round trips and
context. Nothing was held between calls, so the second question about the
same folder paid the whole bill again.

This is a map, not a retrieval pipeline: one walk writes a row per file
(path, size, mtime, language, first line), a second call only re-reads the
files whose mtime or size changed, and the answer is the shape of the tree
with a plain count of what it is not showing.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time

DB = "projindex.db"
# the first line kept per file: enough to know what a file is, not its content
HEAD_CHARS = 120
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build"}

_LANG = {".py": "python", ".js": "javascript", ".ts": "typescript",
         ".tsx": "tsx", ".jsx": "jsx", ".go": "go", ".rs": "rust",
         ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php",
         ".c": "c", ".h": "c", ".cc": "c++", ".cpp": "c++", ".cs": "c#",
         ".swift": "swift", ".sh": "shell", ".sql": "sql", ".md": "markdown",
         ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
         ".html": "html", ".css": "css", ".xml": "xml", ".txt": "text"}


def _conn(data_dir: str) -> sqlite3.Connection:
    path = os.path.join(str(data_dir), DB)
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE IF NOT EXISTS files (
        path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL,
        lang TEXT NOT NULL, head TEXT NOT NULL)""")
    con.execute("CREATE INDEX IF NOT EXISTS files_lang ON files(lang)")
    return con


def _head_of(path: str) -> str:
    """The first line that says something. Read stops at the first newline."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for _ in range(5):                 # skip a licence/short preamble
                line = f.readline(HEAD_CHARS + 1)
                if not line:
                    return ""
                line = line.strip()
                if line:
                    return line[:HEAD_CHARS]
    except OSError:
        return ""
    return ""


def refresh(root: str, data_dir: str) -> dict:
    """One walk; only the files whose size or mtime moved are read again."""
    root = os.path.abspath(str(root))
    con = _conn(data_dir)
    seen = set()
    read = kept = 0
    rows = []
    for dp, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            full = os.path.join(dp, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            seen.add(rel)
            lang = _LANG.get(os.path.splitext(fn)[1].lower(), "")
            rows.append((rel, st.st_size, st.st_mtime, lang))
    known = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT path, size, mtime FROM files")}
    for rel, size, mtime, lang in rows:
        if known.get(rel) == (size, mtime):
            kept += 1
            continue
        head = _head_of(os.path.join(root, rel))
        read += 1
        con.execute("INSERT INTO files (path, size, mtime, lang, head) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                    "size=excluded.size, mtime=excluded.mtime, "
                    "lang=excluded.lang, head=excluded.head",
                    (rel, size, mtime, lang, head))
    gone = [p for p in known if p not in seen]
    for p in gone:
        con.execute("DELETE FROM files WHERE path=?", (p,))
    con.commit()
    con.close()
    return {"files": len(rows), "read": read, "kept": kept, "gone": len(gone)}


def _folder_of(rel: str) -> str:
    return rel.split("/")[0] if "/" in rel else "(top level)"


def summary(root: str, data_dir: str, limit: int = 40) -> str:
    """The shape of the tree, and a plain count of what it is not showing."""
    root = os.path.abspath(str(root))
    refresh(root, data_dir)
    con = _conn(data_dir)
    rows = con.execute("SELECT path, size, lang, head FROM files "
                       "ORDER BY path").fetchall()
    con.close()
    if not rows:
        return "empty: there are no files in that folder"
    by = {}
    for path, size, lang, _head in rows:
        got = by.setdefault(_folder_of(path), {"n": 0, "bytes": 0})
        got["n"] += 1
        got["bytes"] += size
    total = sum(r[1] for r in rows)
    langs = {}
    for _p, _s, lang, _h in rows:
        if lang:
            langs[lang] = langs.get(lang, 0) + 1
    lines = ["%d files, %s, in %d folders under %s"
             % (len(rows), _size(total), len(by),
                os.path.basename(root) or root)]
    if langs:
        lines.append("languages: " + ", ".join(
            "%s %d" % (k, v) for k, v in sorted(
                langs.items(), key=lambda kv: -kv[1])[:8]))
    order = sorted(by.items(), key=lambda kv: -kv[1]["n"])
    for name, got in order[:limit]:
        lines.append("  %s/ %d files, %s" % (name, got["n"],
                                             _size(got["bytes"])))
    if len(order) > limit:
        lines.append("  showing %d of %d folders, %d left out - ask for a "
                     "folder, or use find for a name"
                     % (limit, len(order), len(order) - limit))
    return "\n".join(lines)


def find(data_dir: str, query: str, limit: int = 40) -> str:
    """Paths and first lines matching a name. No file bodies are read."""
    q = str(query or "").strip().lower()
    if not q:
        return "error: say what to look for"
    con = _conn(data_dir)
    rows = con.execute(
        "SELECT path, head FROM files WHERE lower(path) LIKE ? "
        "OR lower(head) LIKE ? ORDER BY path LIMIT ?",
        ("%" + q + "%", "%" + q + "%", int(limit) + 1)).fetchall()
    count = con.execute(
        "SELECT count(*) FROM files WHERE lower(path) LIKE ? "
        "OR lower(head) LIKE ?",
        ("%" + q + "%", "%" + q + "%")).fetchone()[0]
    con.close()
    if not rows:
        return "nothing in the map matches %r" % query
    shown = rows[:limit]
    out = ["%d files match %r; showing %d%s"
           % (count, query, len(shown),
              ", %d left out" % (count - len(shown)) if count > len(shown)
              else "")]
    for path, head in shown:
        out.append("  %s%s" % (path, (" - " + head) if head else ""))
    return "\n".join(out)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else \
                ("%.1f %s" % (n, unit))
        n = n / 1024.0
    return "%d B" % n


def can_write(data_dir: str) -> bool:
    """Whether a map can be kept there at all. A read-only data folder would
    make every call re-walk the tree, which is the cost this removes."""
    try:
        con = _conn(data_dir)
        con.close()
        return True
    except (OSError, sqlite3.Error):
        return False


def forget(data_dir: str) -> None:
    """Drop the map. Nothing else depends on it; a refresh rebuilds it."""
    path = os.path.join(str(data_dir), DB)
    try:
        os.unlink(path)
    except OSError:
        pass
