#!/usr/bin/env python3
"""Fail CI only on tests that are red now and not on the known-red list.

The suite carries tests that are red for reasons of the box rather than the
code (no bubblewrap, running as root, no network), recorded in
tests/ci_known_red.txt. A PR must not add to that list by accident: a new
failure fails the job; a known one that passes now is printed so the list can
shrink. Reads the JUnit XML pytest writes.
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def failures(junit: str) -> set:
    out = set()
    for case in ET.parse(junit).getroot().iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            cls = case.get("classname", "")
            path = cls.replace(".", "/") + ".py"
            out.add(f"{path}::{case.get('name', '')}")
    return out


def known(path: str) -> set:
    p = Path(path)
    if not p.exists():
        return set()
    return {ln.strip() for ln in p.read_text().splitlines()
            if ln.strip() and not ln.startswith("#")}


def main(argv: list) -> int:
    junit, listed = argv[1], argv[2]
    red, ok_red = failures(junit), known(listed)
    new = sorted(red - ok_red)
    fixed = sorted(ok_red - red)
    for t in fixed:
        print(f"now passing, can leave the known-red list: {t}")
    for t in new:
        print(f"NEW FAILURE: {t}")
    print(f"{len(red)} red, {len(new)} new, {len(fixed)} known-red now pass")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
