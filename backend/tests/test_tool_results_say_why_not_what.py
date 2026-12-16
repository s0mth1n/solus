"""A tool result the model relays never carries a Python class name.

Tool results are read by the model and said to him, so "error: TypeError:
'NoneType' object is not subscriptable" reaches a person as a class name
(main 12-16). Every message-shaped result now uses a local _words(e): the
exception's own sentence, or "it did not say why" when it carries none.

The check is structural rather than a list of sites: no return statement in
tools.py may build its value from type(...).__name__. That holds the whole file
and fails with the line number, so the twenty-first site is caught the day it is
written rather than in his chat.
"""

import ast
import pathlib

from solus import tools as tools_mod


def _return_nodes(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Return):
                    yield sub


def _has_type_name(node) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr == "__name__":
            base = sub.value
            if isinstance(base, ast.Call) and getattr(base.func, "id", "") == "type":
                return True
    return False


def test_no_return_in_tools_builds_from_a_type_name():
    src = pathlib.Path(tools_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    # TWO RETURNS ARE ALLOWED AND NAMED: "got dict, not a list of rows" tells
    # the model what shape IT passed, which is feedback about its own call and
    # not a class name for him. Everything else is an exception's class.
    bad = []
    for n in _return_nodes(tree):
        if n.value is None or not _has_type_name(n.value):
            continue
        seg = ast.get_source_segment(src, n) or ""
        if "not a list of rows" in seg:
            continue
        bad.append(f"line {n.lineno}")
    assert not bad, "these returns carry a class name: " + ", ".join(bad)


def test_the_words_helper_keeps_the_sentence_and_drops_the_class():
    assert tools_mod._words(RuntimeError("the page timed out")) == \
        "the page timed out"
    assert tools_mod._words(RuntimeError()) == "it did not say why"
