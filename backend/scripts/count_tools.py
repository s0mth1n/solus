#!/usr/bin/env python3
"""Recount the tool surface, and check that every offered name has a handler.

Row 62 of docs/COMPARISON.md is "tool count and breadth". A count in that
document has to be re-derivable from the tree, so this prints it from the
modules the turn actually loads instead of from a number typed into a cell.

    python3 scripts/count_tools.py            the counts
    python3 scripts/count_tools.py --names    and every name, grouped

The two surfaces are counted apart because they are offered apart: a chat
turn offers FRONT_TOOLS plus the phone tools, a worker turn offers
WORKER_TOOLS plus the Google tools. "Distinct" is the union, which is the
number that answers "how many tools does it have", and the handler line is
what stops a schema from being counted while nothing can run it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solus import phone, tools  # noqa: E402

# Nine names are dispatched by the turn loop in solus/agent.py rather than by
# run_tool, because they act on the turn itself (spawn a worker, read its
# status, update the plan). Listed here so the check below can tell "handled
# somewhere" from "offered with nothing behind it" instead of assuming.
_TURN_LOOP = {
    "delegate_task", "delegate_group", "list_tasks", "task_status",
    "stop_task", "need_access", "note_task", "plan_update", "verify",
}


def _names(schemas) -> list[str]:
    return [t["function"]["name"] for t in schemas]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--names", action="store_true",
                    help="print every tool name, grouped by surface")
    args = ap.parse_args()

    front = _names(tools.FRONT_TOOLS) + _names(phone.tools())
    worker = _names(tools.WORKER_TOOLS) + _names(tools.GOOGLE_TOOLS)
    distinct = sorted(set(front) | set(worker))
    impls = set(tools._IMPLS)

    # A phone tool is run by the phone module and a turn-loop tool by
    # agent.py; both own their own dispatch. Everything else has to be in the
    # one table run_tool looks in.
    unhandled = [n for n in distinct
                 if n not in impls and not n.startswith("phone_")
                 and n not in _TURN_LOOP]

    print("chat turn (front + phone): %d" % len(set(front)))
    print("worker turn (worker + google): %d" % len(set(worker)))
    print("distinct tools: %d" % len(distinct))
    print("with a handler in _IMPLS: %d" % len(impls & set(distinct)))
    print("dispatched by the turn loop (agent.py): %d"
          % len(_TURN_LOOP & set(distinct)))
    print("phone tools (solus/phone.py): %d"
          % len([n for n in distinct if n.startswith("phone_")]))
    print("unhandled: %d%s" % (len(unhandled),
                               (": " + ", ".join(unhandled)) if unhandled else ""))
    world = sorted(tools.TOOLSETS.get("world", ()))
    print("world group (weather, convert, date_math): %d %s"
          % (len(world), ", ".join(world)))

    if args.names:
        print("\n-- chat turn --")
        for n in sorted(set(front)):
            print("  " + n)
        print("\n-- worker turn only --")
        for n in sorted(set(worker) - set(front)):
            print("  " + n)

    return 1 if unhandled else 0


if __name__ == "__main__":
    raise SystemExit(main())
