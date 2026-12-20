#!/usr/bin/env python3
"""Compare a sharded run's reports as one suite, and refuse a missing shard.

WHY THIS IS A SCRIPT AND NOT A LINE OF SHELL (#101). The gate's job is to be
the one place a sharded run is judged, and the failure it exists to prevent is
a shard that silently reports nothing: five of six reports compared as "no new
failures" is a smaller suite passing as the whole one. Deriving the list from
whatever files happen to be in the directory is exactly that hole, so the
count is asserted here, where a test can delete a report and watch it red.

Exit codes are ci_compare's: 0 no new failures, 1 a new failure, 2 the run
cannot be judged.
"""
from __future__ import annotations

import sys
from pathlib import Path

import ci_compare


def main(argv: list) -> int:
    directory, expect, known = Path(argv[1]), int(argv[2]), argv[3]
    # the floor is ci_compare's, and it is an argument here for the same
    # reason it is one there: a test that builds six one-case reports has to
    # say which floor it means, or it tests the floor instead of the union.
    floor = argv[4] if len(argv) > 4 else None
    reports = sorted(directory.glob("junit-*.xml"))
    if len(reports) != expect:
        print(f"expected {expect} shard reports in {directory}, found "
              f"{len(reports)}: a shard that did not report is a red, not a "
              "smaller suite")
        for r in reports:
            print(f"  present: {r.name}")
        return 2
    argv2 = ["shard_gate", ",".join(str(r) for r in reports), known]
    if floor is not None:
        argv2.append(floor)
    return ci_compare.main(argv2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
