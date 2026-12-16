import pytest

import target_mod


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_it_calls_but_never_asserts():
    target_mod.add(1, 2)
    return
