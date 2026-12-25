"""The same file imported under a path that is not string-equal to the
declared one. Tests that put ".." on sys.path import the code under test as
/backend/tests/../stick/x.py, and comparing raw filenames reported that the
code never ran - which is this row's own failure mode, so it is pinned."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import target_mod  # noqa: E402  (imported through a ".." path on purpose)


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_it_runs_the_code_imported_through_a_dotdot_path():
    assert target_mod.add(3, 4) == 7
