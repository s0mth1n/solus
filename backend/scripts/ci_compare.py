#!/usr/bin/env python3
"""Fail CI only on tests that are red now and not on the known-red list.

The suite carries tests that are red for reasons of the box rather than the
code (no bubblewrap, running as root, no network), recorded in
tests/ci_known_red.txt. A PR must not add to that list by accident: a new
failure fails the job; a known one that passes now is printed so the list can
shrink. Reads the JUnit XML pytest writes.
"""
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

#: The suite collects this many tests at 72e472dc (12,421 measured with
#: `pytest --collect-only -q tests`). A run that collects fewer than this did
#: not run the suite - a collection crash, a missing file, a broken import - and
#: must not read as "no new failures". Lower this deliberately, in its own
#: commit, when the suite really shrinks.
COLLECTED_FLOOR = int(os.environ.get("CI_COLLECTED_FLOOR", "12000"))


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
        raise SystemExit(f"the known-red list is missing: {path} - refusing to compare against nothing")
    return {ln.strip() for ln in p.read_text().splitlines()
            if ln.strip() and not ln.startswith("#")}


def counted(junit: str) -> int:
    return sum(1 for _ in ET.parse(junit).getroot().iter("testcase"))


def main(argv: list) -> int:
    junit, listed = argv[1], argv[2]
    # THE FLOOR IS AN ARGUMENT SO IT CAN BE TESTED (12-19). The workflow uses
    # the default; a test that builds a three-case report has to say which
    # floor it means, or it is testing the floor instead of the comparison.
    floor = int(argv[3]) if len(argv) > 3 else COLLECTED_FLOOR
    if not Path(junit).exists():
        print(f"no junit report at {junit}: the suite did not run, so there is nothing to compare")
        return 2
    n = counted(junit)
    if n < floor:
        print(f"only {n} tests in the report, below the floor of {floor}:"
              " this run did not exercise the suite and cannot pass")
        return 2
    # THE LIST'S PROVENANCE IS PRINTED WITH EVERY COMPARISON (12-20). The list
    # drifted a whole day behind the box it grades and nothing in the log said
    # which run it came from, so a stale list read as a gate. Its own header
    # names the run and the sha; printing it here makes the date visible where
    # the comparison happens.
    for ln in Path(listed).read_text().splitlines():
        if ln.startswith("#") and ("workflow run" in ln or " 50" in ln or "RE-RECORDED" in ln):
            print(f"known-red list: {ln.lstrip('# ').strip()}")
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
