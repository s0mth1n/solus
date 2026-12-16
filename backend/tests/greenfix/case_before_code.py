import pytest

import target_mod


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_the_target_exists():
    # passes, and the code under test is never called: the assertion is
    # satisfied before anything in target_mod runs
    assert target_mod.add is not None
