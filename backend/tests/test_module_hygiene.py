"""A module must not define the same top-level name twice.

Four instances of one defect shape in one day: the reminder rule written in
two places, the sentence split defined twice, _CLOCK_IN_TEXT, _DELIVERABLE and
_PATHISH each defined twice with different patterns.  Python keeps the last
definition and says nothing, so whichever copy is written lower silently
decides and every caller above it runs a pattern its author never saw.  This
is the deterministic check for the whole class.
"""
import ast
import collections
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "solus")


def _duplicates(path: str) -> dict:
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    seen = collections.defaultdict(list)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            seen[node.name].append(node.lineno)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    seen[target.id].append(node.lineno)
        elif isinstance(node, ast.AnnAssign) and \
                isinstance(node.target, ast.Name):
            seen[node.target.id].append(node.lineno)
    return {k: v for k, v in seen.items() if len(v) > 1}


@pytest.mark.parametrize(
    "path", sorted(os.path.join(PKG, f) for f in os.listdir(PKG)
                   if f.endswith(".py")),
    ids=lambda p: os.path.basename(p))
def test_no_top_level_name_is_defined_twice(path):
    dups = _duplicates(path)
    assert not dups, "; ".join(f"{k} at lines {v}" for k, v in dups.items())
