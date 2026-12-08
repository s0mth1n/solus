#!/usr/bin/env python3
"""Regression gate: run before every push.

Runs the whole test suite (every pinned bug, every PARITY check's test)
and compares the failing set with docs/regress_baseline.json, the set that
failed on the last accepted head (known flaky tests, with the reason).
Any failure NOT in the baseline blocks the push: fix it or revert. A
baseline test that now passes is reported so it can be removed.

    python3 scripts/regress_gate.py            # run and compare
    python3 scripts/regress_gate.py --shard 1/3 ; --shard 2/3 ; --shard 3/3 ;
    python3 scripts/regress_gate.py --merge     # when one call is time-capped
    python3 scripts/regress_gate.py --accept   # after a clean gate: record
                                               # this head's failures as the
                                               # new baseline
Exit 0 = ship, 1 = regression.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
BASE = os.path.join(os.path.dirname(BACKEND), "docs", "regress_baseline.json")


def test_files(shard: str) -> list:
    """All test files, or shard "i/n" of them (round robin over the sorted
    list, test_fixes alone in shard 1) for runners with a time cap."""
    files = sorted(f"tests/{f}" for f in os.listdir(os.path.join(
        BACKEND, "tests")) if f.startswith("test_") and f.endswith(".py"))
    if not shard:
        return files
    i, n = (int(x) for x in shard.split("/"))
    heavy = "tests/test_fixes.py"
    rest = [f for f in files if f != heavy]
    if i == 1:
        return [heavy]
    return [f for k, f in enumerate(rest) if k % (n - 1) == i - 2]


def run_suite(shard: str = "") -> tuple:
    r = subprocess.run(
        [sys.executable, "-m", "pytest", *test_files(shard), "-q", "-n", "4",
         "--dist", "load", "-p", "no:cacheprovider", "-rf"],
        cwd=BACKEND, capture_output=True, text=True)
    failed = sorted({ln.split(" ", 2)[1].split(" - ")[0]
                     for ln in r.stdout.splitlines()
                     if ln.startswith("FAILED ")})
    tail = [ln for ln in r.stdout.splitlines()
            if " passed" in ln or " failed" in ln][-1:]
    return failed, (tail[0] if tail else r.stdout[-200:])


def main() -> int:
    base = {}
    if os.path.exists(BASE):
        base = json.load(open(BASE))
    known = set(base.get("known_flaky", {}))
    shard = ""
    if "--shard" in sys.argv:
        shard = sys.argv[sys.argv.index("--shard") + 1]
    if "--merge" in sys.argv:
        failed, summary = [], "merged shards"
        for fn in sorted(os.listdir("/tmp")):
            if fn.startswith("gate_shard_"):
                failed += json.load(open("/tmp/" + fn))
        failed = sorted(set(failed))
    else:
        failed, summary = run_suite(shard)
        if shard:
            json.dump(failed, open(f"/tmp/gate_shard_{shard.replace('/', '_')}.json", "w"))
    new = [f for f in failed if f not in known]
    fixed = [k for k in known if k not in failed]
    print(summary)
    if "--accept" in sys.argv and not new:
        base["known_flaky"] = {k: base.get("known_flaky", {}).get(
            k, "failed on accepted head") for k in failed}
        json.dump(base, open(BASE, "w"), indent=1, sort_keys=True)
        print("baseline updated:", len(failed), "known")
    for f in fixed:
        print("now passing (drop from baseline):", f)
    if new:
        print("REGRESSION, do not ship:")
        for f in new:
            print("  ", f)
        return 1
    print("gate clean: no new failures vs the accepted head")
    return 0


if __name__ == "__main__":
    sys.exit(main())
