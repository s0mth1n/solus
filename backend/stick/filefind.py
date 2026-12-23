"""Find a phrase in the files he can read, in one call.

Measured before this (row 22's tree): answering "where did I write about the
deposit" meant list_files and then read_file per file - 1,500 tool calls and
190,000 characters - or the shell, which a reduced worker does not have. That
is not an answer, it is a refusal with extra steps.

The reply is usable on its own: file, line number and the matching line, and
it says how many matches there were and how many it is not showing. A list of
paths would only make him ask again.
"""
from __future__ import annotations

import os

# the same folders a project map skips: nothing he wrote lives in them
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
             ".idea", ".vscode"}
MAX_FILE_BYTES = 4 * 1024 * 1024     # bigger than this is not a text file he reads
LINE_CHARS = 200


def _is_text(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(2048)
    except OSError:
        return False
    return b"\x00" not in chunk


def search(root: str, query: str, limit: int = 40,
           show_path: str = "") -> dict:
    """Every line containing `query`, case-insensitively, up to `limit`.

    Returns {"hits": [(path, lineno, line)], "matches", "files", "shown",
    "left_out", "skipped_big", "skipped_binary"}. `matches` is the count over
    every file, not the number returned, because the reply has to be able to
    say what it is not showing.
    """
    q = (query or "").strip()
    out = {"hits": [], "matches": 0, "files": 0, "shown": 0, "left_out": 0,
           "skipped_big": 0, "skipped_binary": 0, "query": q}
    if not q:
        return out
    needle = q.lower()
    limit = max(1, int(limit))
    for dp, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            full = os.path.join(dp, fn)
            if os.path.islink(full):
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            if size > MAX_FILE_BYTES:
                out["skipped_big"] += 1
                continue
            if not _is_text(full):
                out["skipped_binary"] += 1
                continue
            rel = os.path.relpath(full, show_path) if show_path else full
            rel = rel.replace(os.sep, "/")
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as f:
                    for n, line in enumerate(f, 1):
                        if needle in line.lower():
                            out["matches"] += 1
                            out["files"] += 0 if any(
                                h[0] == rel for h in out["hits"]) else 1
                            if len(out["hits"]) < limit:
                                out["hits"].append(
                                    (rel, n, line.strip()[:LINE_CHARS]))
            except OSError:
                continue
    out["shown"] = len(out["hits"])
    out["left_out"] = max(0, out["matches"] - out["shown"])
    return out


def render(got: dict, where: str = "") -> str:
    """The sentence he reads: what matched, where, and what is not shown."""
    q = got.get("query") or ""
    if not got.get("matches"):
        tail = ""
        if got.get("skipped_binary") or got.get("skipped_big"):
            tail = (" (%d binary and %d over %d MB were not read)"
                    % (got.get("skipped_binary", 0), got.get("skipped_big", 0),
                       MAX_FILE_BYTES // (1024 * 1024)))
        return f"Nothing in {where or 'those files'} contains {q!r}{tail}."
    head = ("%d match%s in %d file%s for %r"
            % (got["matches"], "" if got["matches"] == 1 else "es",
               got["files"], "" if got["files"] == 1 else "s", q))
    if got.get("left_out"):
        head += (" - showing %d, %d left out, so narrow the phrase"
                 % (got["shown"], got["left_out"]))
    lines = [head]
    for path, n, line in got["hits"]:
        lines.append("  %s:%d: %s" % (path, n, line))
    return "\n".join(lines)
