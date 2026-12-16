"""A variable one test sets is gone before the next one runs.

The loop policy was one instance of shared process state; os.environ is the
other, and it is worse because the value survives across files. This pins
the restore itself and then proves it end to end with two tests in file
order, which is the only way to see a between-tests leak.
"""
import os

from conftest import restore_env

_MARK = "SOLUS_ENV_LEAK_PROBE"


def test_restore_env_removes_what_was_added_and_puts_back_what_changed():
    before = {"A": "1", "B": "2"}
    os.environ["A"] = "changed"
    os.environ["NEW"] = "x"
    os.environ.pop("B", None)
    restore_env(before)
    assert os.environ["A"] == "1"
    assert os.environ["B"] == "2"
    assert "NEW" not in os.environ


def test_a_direct_env_write_survives_this_test_only():
    os.environ[_MARK] = "set-by-the-previous-test"
    assert os.environ[_MARK] == "set-by-the-previous-test"


def test_the_next_test_does_not_see_it():
    # runs after the test above in file order: if the autouse fixture ever
    # stops restoring, this is the test that says so
    assert _MARK not in os.environ, os.environ.get(_MARK)
