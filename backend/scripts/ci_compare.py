#!/usr/bin/env python3
"""Fail CI only on tests that are red now and not on the known-red list.

The suite carries tests that are red for reasons of the box rather than the
code (no bubblewrap, running as root, no network), recorded in
tests/ci_known_red.txt. A PR must not add to that list by accident: a new
failure fails the job; a known one that passes now is printed so the list can
shrink. Reads the JUnit XML pytest writes.

IT ALSO CERTIFIES THAT THE TESTS THAT MATTER RAN (12-21, #490). A skipped test
sits in the same "1 passed, 1 skipped" line as a passing one, so the deploy
rehearsals skipped for two days while their file read as green - and a skip
that appears in a pass count is a false green however honest its reason. The
tests in tests/ci_must_run.txt must be in the report and must have passed;
skipped, absent and failed each fail this step and print which.

THE FOUR STATES ARE #355's (12-21). A reconciliation has to tell passing,
skipped, absent and failed apart, and this step answers all four for the
must-run list: "absent" is a case that is not in the report at all, which is
what a rename, a deleted file and a broken import all look like in a junit.
The known-red comparison keeps its own two answers, because a known red is
either still red or has started passing and neither of those is a skip.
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

#: The tests that must actually run for this step to certify anything (#490).
#: The workflow's compare step runs from backend/, so this is the file it
#: reads; the path is also the fifth argument so a test can point it at its own.
MUST_RUN = "tests/ci_must_run.txt"

PASSED, FAILED, SKIPPED, ABSENT = "passed", "failed", "skipped", "absent"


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


def states(junit: str) -> dict:
    """Every case in the report, by name, and what happened to it.

    A case with <failure> or <error> failed, a case with <skipped> skipped
    (with the reason the report carries, so the line says why and not just
    that), anything else passed. A name that is not here at all is absent, and
    the caller decides what that means: nothing collected it.
    """
    out = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        name = (case.get("classname", "").replace(".", "/") + ".py::"
                + case.get("name", ""))
        skipped = case.find("skipped")
        if case.find("failure") is not None or case.find("error") is not None:
            out[name] = (FAILED, "")
        elif skipped is not None:
            why = skipped.get("message") or skipped.text or ""
            out[name] = (SKIPPED, " ".join(why.split())[:200])
        else:
            out[name] = (PASSED, "")
    return out


def required(path: str) -> list | None:
    """The must-run entries, or None when the list itself cannot be read.

    None is "could not check", not "nothing is required": a gate that cannot
    find the list of tests it must certify has certified nothing, and reading
    it as an empty list is the shape this whole file exists to refuse.
    """
    p = Path(path)
    if not p.exists():
        return None
    return [ln.strip() for ln in p.read_text().splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def must_run(entries: list, seen: dict) -> list:
    """Every entry that did not run, as (name, state, why).

    An entry is `path::test` for one test, or `path::*` for a whole file: at
    least one case from that file must be in the report, and every case in it
    must have passed. The whole-file form is what a module-level skip needs -
    one line per file, not 26 lines that bury the other findings.
    """
    bad = []
    for entry in entries:
        if entry.endswith("::*"):
            prefix = entry[:-1]              # keep the trailing "::"
            cases = {n: v for n, v in seen.items() if n.startswith(prefix)}
            if not cases:
                bad.append((entry, ABSENT,
                            "no case from this file is in the report: nothing"
                            " collected it"))
                continue
            for state in (FAILED, SKIPPED):
                hit = [why for n, (st, why) in cases.items() if st == state]
                if hit:
                    bad.append((entry, state,
                                f"{len(hit)} of {len(cases)} cases {state}"
                                + (f": {hit[0]}" if hit[0] else "")))
                    break
        else:
            state, why = seen.get(entry, (ABSENT, "not in the report: nothing"
                                                 " collected it"))
            if state != PASSED:
                bad.append((entry, state, why))
    return bad


def main(argv: list) -> int:
    junit, listed = argv[1], argv[2]
    # THE FLOOR IS AN ARGUMENT SO IT CAN BE TESTED (12-19). The workflow uses
    # the default; a test that builds a three-case report has to say which
    # floor it means, or it is testing the floor instead of the comparison.
    floor = int(argv[3]) if len(argv) > 3 else COLLECTED_FLOOR
    # THE MUST-RUN LIST IS AN ARGUMENT FOR THE SAME REASON (12-21): a test
    # that builds its own junit has to say which list it is certifying
    # against, and the workflow passes nothing so it reads the real one.
    must_path = argv[4] if len(argv) > 4 else MUST_RUN
    if not Path(junit).exists():
        print(f"no junit report at {junit}: the suite did not run, so there is nothing to compare")
        return 2
    n = counted(junit)
    if n < floor:
        print(f"only {n} tests in the report, below the floor of {floor}:"
              " this run did not exercise the suite and cannot pass")
        return 2
    seen = states(junit)
    red, ok_red = failures(junit), known(listed)
    new = sorted(red - ok_red)
    fixed = sorted(ok_red - red)
    for t in fixed:
        print(f"now passing, can leave the known-red list: {t}")
    for t in new:
        print(f"NEW FAILURE: {t}")
    print(f"{len(red)} red, {len(new)} new, {len(fixed)} known-red now pass")

    entries = required(must_path)
    if entries is None:
        print(f"no must-run list at {must_path}: this run cannot say whether"
              " the tests that matter ran, so it certifies nothing")
        return 2
    bad = must_run(entries, seen)
    for name, state, why in bad:
        print(f"MUST RUN, BUT {state.upper()}: {name}"
              + (f" - {why}" if why else ""))
    print(f"{len(entries)} must run, {len(entries) - len(bad)} did")
    return 1 if (new or bad) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
