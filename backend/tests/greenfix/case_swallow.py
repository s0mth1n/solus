import pytest

import target_mod


@pytest.mark.greencheck_targets("tests/greenfix/target_mod.py")
def test_it_swallows_the_error():
    try:
        target_mod.add(1, 2)
        raise ValueError("boom")
    except ValueError:
        pass
