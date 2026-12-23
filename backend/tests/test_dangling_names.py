"""The merge gate for a call to a name nothing defines.

Two merges on 12-17 were text-clean and broken: git showed no conflict and
the tree called a function that existed in neither parent
(`tools.front_door_names` after the door was replaced). compileall does not
see it, because the call sits in a branch no test reaches. This is the check
that does, and the test that keeps the check honest: a planted dangling name
must fail the gate, and a clean tree must not.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import dangling_names  # noqa: E402


def _pkg(tmp_path, files):
    root = tmp_path / "pkg"
    root.mkdir()
    for name, body in files.items():
        (root / name).write_text(body)
    return str(root)


def test_a_call_to_a_name_no_module_defines_is_a_failure(tmp_path):
    """The shape of both of tonight's breaks: a module imported by name, and
    an attribute of it that no longer exists anywhere in the tree."""
    root = _pkg(tmp_path, {
        "tools.py": "def front_call_allowed(*a):\n    return True\n",
        "agent.py": ("from . import tools\n"
                     "def run():\n"
                     "    if not tools.front_door_names(None):\n"
                     "        return 'refused'\n"
                     "    return tools.front_call_allowed(None)\n"),
    })
    dangling, _advisory = dangling_names.check(root)
    assert [(w, why) for _f, _l, w, why in dangling] == [
        ("tools.front_door_names", "tools.py has no front_door_names")], dangling
    assert dangling_names.main([root]) == 1


def test_a_name_that_still_exists_passes(tmp_path):
    """The other direction: the check cannot be satisfied by failing every
    module attribute, and a helper that moved is resolved through its import."""
    root = _pkg(tmp_path, {
        "tools.py": "def front_call_allowed(*a):\n    return True\n",
        "agent.py": ("from . import tools\n"
                     "def run():\n"
                     "    return tools.front_call_allowed(None)\n"),
    })
    dangling, _advisory = dangling_names.check(root)
    assert dangling == [], dangling
    assert dangling_names.main([root]) == 0


def test_a_member_that_shares_its_module_name_is_not_the_module(tmp_path):
    """`from .words import words` binds a list, not words.py. Reading it as
    the module made `words.count(tok)` a dangling name on a clean tree."""
    root = _pkg(tmp_path, {
        "words.py": "def words():\n    return []\n",
        "store.py": ("from .words import words\n"
                     "def n(tok, text):\n"
                     "    return words(text).count(tok)\n"),
    })
    dangling, _advisory = dangling_names.check(root)
    assert dangling == [], dangling


def test_the_tree_this_runs_in_is_clean(tmp_path):
    """The real tree, not a fixture: a gate that only passes on toy input is
    a gate nobody will run."""
    here = os.path.join(os.path.dirname(__file__), "..", "stick")
    dangling, _advisory = dangling_names.check(here)
    assert dangling == [], dangling
