#!/usr/bin/env python3
"""No key in the tree (VISION rule 67, "never in code").

Walks the tracked files under backend/stick, backend/scripts, deploy and docs
and reports every line that holds a key-shaped credential, using the same
shapes the redaction layer hides (stick/redact.py _KEY_SHAPES, whose shapes
came from Hermes, MIT) plus a private-key block header. It never prints the
matched value: a hit is the path, the line number and the kind of key.

The scan-the-tree idea is ZeroClaw's leak detector (MIT/Apache-2.0,
COMPARISON row 52), reimplemented. tests/ is not scanned: its fixtures hold
fake keys on purpose. Four documents are not read at all, because they hold
his own chats and are not to be read by tools (see SKIP_FILES).

    python scripts/key_scan.py   # 0 clean, 1 a key-shaped line, 2 nothing read
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
REPO = os.path.dirname(BACKEND)
sys.path.insert(0, BACKEND)

DEFAULT_ROOTS = ("backend/stick", "backend/scripts", "deploy", "docs")
#: his own chats: never opened by a tool, this one included
SKIP_FILES = frozenset((
    "docs/BEHAVIOUR-FROM-CHATS.md",
    "docs/BEHAVIOUR-FROM-INS-CHATS.md",
    "docs/chats/INS-CHATS.md",
    "docs/MORE-PATTERNS.md",
))
SKIP_DIRS = ("docs/chats/",)
ALLOW_FILE = os.path.join(HERE, "key_scan_allow.txt")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def _shapes():
    from stick import redact
    out = []
    for p in redact._KEY_SHAPES:
        hints = redact._HINTS.get(p) or ()
        kind = (hints[0].strip(":_.") or "key") if hints else "key"
        out.append((kind, p))
    out.append(("private-key", _PEM))
    return out


def _tracked(roots) -> list:
    try:
        got = subprocess.run(["git", "-C", REPO, "ls-files", "--", *roots],
                             capture_output=True, text=True, check=True)
        files = [f for f in got.stdout.splitlines() if f]
    except (OSError, subprocess.CalledProcessError):
        files = []
        for r in roots:
            for d, _s, fs in os.walk(os.path.join(REPO, r)):
                files += [os.path.relpath(os.path.join(d, f), REPO)
                          for f in fs]
    return [f for f in files if f not in SKIP_FILES
            and not f.startswith(SKIP_DIRS)]


def allowed() -> set:
    """path:line entries a person checked and gave a reason for."""
    out = set()
    try:
        for line in open(ALLOW_FILE, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if line:
                out.add(line)
    except OSError:
        pass
    return out


def scan(paths=None) -> list:
    """(path, line_no, kind) for every key-shaped line. `paths` are files
    (absolute, or relative to the repo); None scans the default roots."""
    files = _tracked(DEFAULT_ROOTS) if paths is None else list(paths)
    shapes = _shapes()
    hits = []
    for rel in files:
        path = rel if os.path.isabs(rel) else os.path.join(REPO, rel)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except OSError:
            continue
        for n, line in enumerate(lines, 1):
            for kind, pat in shapes:
                if pat.search(line):
                    hits.append((rel, n, kind))
                    break
    return hits


def unallowed(hits) -> list:
    ok = allowed()
    return [h for h in hits if f"{h[0]}:{h[1]}" not in ok]


def main(paths=None) -> int:
    """0 no key-shaped line, 1 one or more, 2 nothing could be read: a scan
    that read no file has not checked anything and must not say clean."""
    files = _tracked(DEFAULT_ROOTS) if paths is None else list(paths)
    readable = [f for f in files if os.path.isfile(
        f if os.path.isabs(f) else os.path.join(REPO, f))]
    if not readable:
        print("could not check: no file to read under "
              + ", ".join(DEFAULT_ROOTS if paths is None else ["the paths given"]))
        return 2
    bad = unallowed(scan(readable))
    for path, n, kind in bad:
        print(f"{path}:{n}: a {kind} key shape (value not shown)")
    if bad:
        print(f"{len(bad)} key-shaped line(s) in the tree. Remove the key, or "
              "add path:line to scripts/key_scan_allow.txt with the reason "
              "it is not a real key.")
        return 1
    print("no key-shaped line in the tree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
