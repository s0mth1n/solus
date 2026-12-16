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


GAP_LIST = os.path.join(ROOT, "docs", "GAP-LIST.md")
AUDIT = os.path.join(ROOT, "backend", "scripts", "score_audit.py")


def regenerate_gap_list() -> str:
    """Rewrite docs/GAP-LIST.md as part of the release.

    The list is generated from the markers in COMPARISON.md, and nothing in
    those markers changes when a row lands, so it drifts the moment a release
    ships work that closed one. Regenerating it here means a release commit
    carries a list that matches it, and a row that landed cannot sit in the
    list as open until someone remembers to run the generator.

    The generator is on the same tree as this script only once the gap-list
    work is merged; when it is not there, this says so rather than writing a
    list from nothing.
    """
    if not os.path.exists(AUDIT):
        return ("gap list not regenerated: backend/scripts/score_audit.py is "
                "not in this tree")
    if not os.path.exists(GAP_LIST):
        return ("gap list not regenerated: docs/GAP-LIST.md is not in this "
                "tree (it arrives with the gap-list work)")
    import subprocess
    try:
        p = subprocess.run([sys.executable, AUDIT, "--gaps", GAP_LIST,
                            "--no-tests"], capture_output=True, text=True,
                           timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"gap list NOT regenerated: {type(e).__name__}: {e}"
    out = (p.stdout or "").strip().splitlines()
    tail = out[-1] if out else ""
    if p.returncode != 0:
        return ("gap list NOT regenerated (the closed-rows file is not "
                "usable, so no list was written): " + (p.stderr or tail)[-300:])
    return "gap list regenerated: " + (tail or "docs/GAP-LIST.md")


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
    # in the same commit as the release, so the list matches what shipped
    print(regenerate_gap_list())
    print("next: commit VERSION, CHANGELOG.md and docs/GAP-LIST.md, tag it, "
          "and the build hash is read at run time")
    return 0


if __name__ == "__main__":
    sys.exit(main())
