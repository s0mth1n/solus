#!/usr/bin/env python3
"""Print the test files one shard of the suite should run.

WHY BY RUNTIME AND NOT BY COUNT (#101). `tests/test_fixes.py` alone is 629s of
the suite's 5,357s of test time. Split the files by count and one shard gets it
and becomes the slowest by an order of magnitude, which is the failure mode
this issue already warns about. So the split is greedy over measured seconds:
the biggest file goes first, into whichever shard is currently lightest.

WHERE THE SECONDS COME FROM. `tests/shard_plan.json`, generated from the junit
artifact of a real run (`--plan-from junit.xml`). A file the plan does not know
is spread by a stable hash of its path, so a new test file lands in a shard
deterministically instead of all landing in shard 1, and the next regeneration
picks it up with its real time.

THE PLAN IS A HINT, NOT A GATE. A wrong plan makes a shard slower or faster; it
cannot make a test disappear, because the shards are the union of the files in
`tests/` - every file is assigned exactly once, whether the plan knows it or
not.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
PLAN = BACKEND / "tests" / "shard_plan.json"


def test_files() -> list:
    """Every test file, as a path relative to the backend directory."""
    return sorted(str(p.relative_to(BACKEND))
                  for p in (BACKEND / "tests").glob("test_*.py"))


def load_plan(path: Path) -> dict:
    if not path.exists():
        return {}
    return dict(json.loads(path.read_text()).get("files") or {})


def weights(files: list, plan: dict) -> dict:
    """Seconds per file. Unknown files get a hash-stable weight.

    The weight is the median of the plan rather than zero: a file nobody has
    measured is not free, and treating it as free is how a shard ends up
    holding a dozen unmeasured files.
    """
    known = [v for v in plan.values() if v > 0]
    median = sorted(known)[len(known) // 2] if known else 1.0
    out = {}
    for f in files:
        if f in plan:
            out[f] = float(plan[f])
        else:
            h = int(hashlib.sha1(f.encode()).hexdigest()[:8], 16)
            out[f] = median * (0.5 + (h % 100) / 100.0)
    return out


def split(files: list, plan: dict, of: int) -> list:
    """Greedy: biggest file first into the lightest shard."""
    w = weights(files, plan)
    shards = [[] for _ in range(of)]
    load = [0.0] * of
    for f in sorted(files, key=lambda f: (-w[f], f)):
        i = min(range(of), key=lambda i: (load[i], i))
        shards[i].append(f)
        load[i] += w[f]
    return shards


def plan_from_junit(junit: str) -> dict:
    """Seconds per test file, summed from a junit report's testcases."""
    per = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        cls = case.get("classname", "")
        path = cls.replace(".", "/") + ".py"
        per[path] = per.get(path, 0.0) + float(case.get("time") or 0)
    return {k: round(v, 2) for k, v in sorted(per.items())}


def main(argv: list) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int)
    ap.add_argument("--of", type=int, default=6)
    ap.add_argument("--plan-from", metavar="JUNIT")
    ap.add_argument("--write-plan", action="store_true")
    a = ap.parse_args(argv[1:])

    if a.plan_from:
        plan = plan_from_junit(a.plan_from)
        if a.write_plan:
            total = round(sum(plan.values()), 1)
            PLAN.write_text(json.dumps({"total_s": total, "files": plan},
                                       indent=0, sort_keys=True))
        print(f"{len(plan)} files, {sum(plan.values()):.0f}s", file=sys.stderr)
        return 0

    if not a.shard:
        ap.error("--shard is required unless --plan-from is given")
    files = test_files()
    shards = split(files, load_plan(PLAN), a.of)
    print(" ".join(shards[a.shard - 1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
