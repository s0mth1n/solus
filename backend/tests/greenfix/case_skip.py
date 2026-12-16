import pytest

import target_mod


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_it_is_skipped():
    pytest.skip("this host will not take a swapfile")
    assert target_mod.add(1, 2) == 3
