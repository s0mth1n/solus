#!/usr/bin/env python3
"""Cut a release: bump VERSION, stamp the build, and refuse to do it without
a changelog entry.

    python3 scripts/release.py 1.0.1            # release 1.0.1
    python3 scripts/release.py --check          # is the current one released?
    python3 scripts/release.py --new            # print the next number

A release is: VERSION holds the number, CHANGELOG.md has an entry for that
same number written for him, and the build hash goes with it at read time
(buildinfo.sha(), never stored here). If the entry is missing or empty the
command refuses, because a version with no changelog is exactly the state
this exists to prevent.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_FILE = os.path.join(ROOT, "VERSION")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
REQUIRED = ("what changed", "what it means for him", "what he has to do")


def read_version() -> str:
    try:
        with open(VERSION_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def read_changelog() -> str:
    try:
        with open(CHANGELOG, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def entry_for(text: str, version: str) -> str:
    """The changelog entry body for one version, or ''."""
    m = re.search(rf"^##\s+{re.escape(version)}\s*(?:-.*)?$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def problems(version: str, text: str) -> list[str]:
    body = entry_for(text, version)
    if not body.strip():
        return [f"CHANGELOG.md has no entry for {version}. Write the entry "
                f"first: what changed, what it means for him, what he has "
                f"to do."]
    low = body.lower()
    missing = [s for s in REQUIRED if s not in low]
    if missing:
        return [f"the {version} entry is missing: " + ", ".join(missing)]
    if not re.search(r"^\s*-\s+\S", body, re.M):
        return [f"the {version} entry has no bullets; it says nothing"]
    return []


def next_version(cur: str) -> str:
    parts = [int(x) for x in re.findall(r"\d+", cur)] or [0, 0, 0]
    while len(parts) < 3:
        parts.append(0)
    parts[2] += 1
    return ".".join(str(p) for p in parts[:3])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("version", nargs="?", help="the version to release")
    ap.add_argument("--check", action="store_true",
                    help="check the current VERSION has a complete entry")
    ap.add_argument("--new", action="store_true", help="print the next number")
    a = ap.parse_args(argv)
    cur = read_version()
    text = read_changelog()
    if a.new:
        print(next_version(cur))
        return 0
    if a.check:
        if not cur:
            print("no VERSION file")
            return 1
        bad = problems(cur, text)
        for b in bad:
            print(b)
        if not bad:
            print(f"{cur} is releasable: the changelog entry is complete.")
        return 1 if bad else 0
    if not a.version:
        print("usage: release.py <version> | --check | --new")
        return 2
    if not re.fullmatch(r"\d+\.\d+\.\d+", a.version):
        print(f"{a.version} is not a version number (x.y.z)")
        return 2
    bad = problems(a.version, text)
    if bad:
        for b in bad:
            print("refused: " + b)
        return 1
    with open(VERSION_FILE, "w") as f:
        f.write(a.version + "\n")
    print(f"released {a.version} (was {cur or 'none'})")
    print("next: commit VERSION and CHANGELOG.md, tag it, and the build hash "
          "is read at run time")
    return 0


if __name__ == "__main__":
    sys.exit(main())
