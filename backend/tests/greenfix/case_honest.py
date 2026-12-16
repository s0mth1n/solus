import pytest

import target_mod


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_the_sum_is_right():
    assert target_mod.add(1, 2) == 3
