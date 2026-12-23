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
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stick import phone, tools  # noqa: E402

# Nine names are dispatched by the turn loop in stick/agent.py rather than by
# run_tool, because they act on the turn itself (spawn a worker, read its
# status, update the plan). This set is a CLAIM, and the check below verifies
# it: every name here must appear in agent.py's own dispatch, parsed the way
# phone.py's _dispatch is. need_access was exempted here while the front had
# nothing to run for it, which is how a blocked worker could not hand back
# and the count script still said the tree was clean (row 12-17).
_TURN_LOOP = {
    "delegate_task", "delegate_group", "list_tasks", "task_status",
    "stop_task", "need_access", "note_task", "plan_update", "verify",
}


def _names(schemas) -> list[str]:
    return [t["function"]["name"] for t in schemas]


def _phone_dispatch_names(path=None) -> set[str]:
    """The names stick/phone.py's _dispatch actually answers.

    Read from the source rather than assumed: the phone module declares its
    tools in tools() and dispatches them with an if-chain, so a name can be
    offered and declared while nothing answers it. Parsing the chain is what
    makes that visible; a prefix check would call it handled because of how
    it is spelled.
    """
    src_path = path or (Path(__file__).resolve().parents[1] / "stick" / "phone.py")
    tree = ast.parse(Path(src_path).read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                or node.name != "_dispatch":
            continue
        for sub in ast.walk(node):
            # name == "x"
            if isinstance(sub, ast.Compare) and len(sub.comparators) == 1:
                left, right = sub.left, sub.comparators[0]
                if isinstance(left, ast.Name) and left.id == "name" \
                        and isinstance(right, ast.Constant) \
                        and isinstance(right.value, str):
                    found.add(right.value)
                # name in ("a", "b") and name not in ("a", "b")
                if isinstance(left, ast.Name) and left.id == "name" \
                        and isinstance(right, (ast.Tuple, ast.List)):
                    for elt in right.elts:
                        if isinstance(elt, ast.Constant) \
                                and isinstance(elt.value, str):
                            found.add(elt.value)
    return found


def _turn_loop_dispatch_names(path=None) -> set[str]:
    """The names stick/agent.py's own tool dispatchers answer.

    Read from the source, not assumed from _TURN_LOOP: the turn-loop tools are
    dispatched by an if-chain inside the agent's front and worker tool
    handlers, so a name can be exempted here while nothing answers it. That is
    exactly what happened to need_access, and a list of promises cannot notice
    it. Parsing the chain is the same treatment phone.py's _dispatch gets.
    """
    src_path = path or (Path(__file__).resolve().parents[1] / "stick" / "agent.py")
    tree = ast.parse(Path(src_path).read_text(encoding="utf-8"))
    handlers = {"_front_tool_inner", "_worker_tool_inner", "_worker_tool"}
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                or node.name not in handlers:
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Compare) or len(sub.comparators) != 1:
                continue
            left, right = sub.left, sub.comparators[0]
            if not (isinstance(left, ast.Name) and left.id == "name"):
                continue
            # name == "x"
            if isinstance(right, ast.Constant) and isinstance(right.value, str):
                found.add(right.value)
            # name in ("a", "b")
            elif isinstance(right, (ast.Tuple, ast.List)):
                for elt in right.elts:
                    if isinstance(elt, ast.Constant) \
                            and isinstance(elt.value, str):
                        found.add(elt.value)
    return found


def unhandled_names(distinct, impls, phone_names, turn_loop=None,
                    turn_dispatch=None) -> list[str]:
    """Offered names with nothing behind them.

    A phone tool is handled when stick/phone.py's _dispatch answers it, not
    because it starts with phone_ and not because it is declared in tools():
    a name that merely looks like one (phone_bogus_tool) has to count as
    unhandled, or the check measures the spelling of a tool instead of its
    handler. The turn-loop set is a list of names for the same reason.
    """
    turn_loop = _TURN_LOOP if turn_loop is None else turn_loop
    phone_handled = set(phone_names) & _phone_dispatch_names()
    # A TURN-LOOP NAME IS HANDLED WHEN agent.py ANSWERS IT, not because it is
    # on the list: the list says where the handler should be, the parse says
    # whether it is there.
    turn_dispatch = (_turn_loop_dispatch_names()
                     if turn_dispatch is None else turn_dispatch)
    turn_handled = set(turn_loop) & set(turn_dispatch)
    # and a name still on the list with nothing behind it is unhandled in its
    # own right, so losing a handler reds here instead of going quiet
    promised_without_a_handler = sorted(set(turn_loop) - set(turn_dispatch))
    return sorted({n for n in distinct
                   if n not in impls and n not in phone_handled
                   and n not in turn_handled}
                  | {n for n in promised_without_a_handler if n in distinct})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--names", action="store_true",
                    help="print every tool name, grouped by surface")
    args = ap.parse_args()

    front = _names(tools.FRONT_TOOLS) + _names(phone.tools())
    worker = _names(tools.WORKER_TOOLS) + _names(tools.GOOGLE_TOOLS)
    distinct = sorted(set(front) | set(worker))
    impls = set(tools._IMPLS)
    # What the phone module actually declares, not a prefix that looks like it.
    phone_names = set(_names(phone.tools()))

    unhandled = unhandled_names(distinct, impls, phone_names)

    print("chat turn (front + phone): %d" % len(set(front)))
    print("worker turn (worker + google): %d" % len(set(worker)))
    print("distinct tools: %d" % len(distinct))
    print("with a handler in _IMPLS: %d" % len(impls & set(distinct)))
    turn_dispatch = _turn_loop_dispatch_names()
    print("dispatched by the turn loop (agent.py): %d"
          % len(_TURN_LOOP & set(distinct)))
    print("turn-loop names with a handler in agent.py: %d of %d%s"
          % (len(_TURN_LOOP & turn_dispatch), len(_TURN_LOOP),
             "" if _TURN_LOOP <= turn_dispatch else
             " (missing: " + ", ".join(sorted(_TURN_LOOP - turn_dispatch))
             + ")"))
    print("phone tools declared by stick/phone.py: %d" % len(phone_names))
    print("phone names _dispatch answers: %d" % len(_phone_dispatch_names()))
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
