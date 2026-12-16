"""One test in this file declares, one does not: strict mode's whole case."""
import pytest

import target_mod


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_it_declares_and_runs():
    assert target_mod.add(2, 2) == 4


def test_it_does_not_declare():
    assert 1 == 1
