"""The wait helper is a wait for a state, not a shorter sleep.

The thing worth pinning is the property the three flaky sites needed: a state
that arrives later than the old fixed wait still passes, because the wait is
bounded by the condition rather than by a duration. These tests drive `until`
with an injected clock, so they take no real time.
"""
import pytest

from waiting import until


class _Clock:
    """A clock that only moves when the wait sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = 0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps += 1
        self.now += seconds


def test_a_state_that_arrives_later_than_the_old_fixed_wait_still_passes():
    """THE FLIP THIS FIXES: a start that takes 7s on a loaded runner.

    The old code waited 5s and then asserted, so it read "still not running"
    and blamed the product. With the wait on the state, 7s is simply later.
    Bites: set DEFAULT_TIMEOUT_S back to 5 and this raises.
    """
    clock = _Clock()
    ready_at = 7.0

    def ready():
        return "running" if clock.now >= ready_at else None

    # no timeout passed on purpose: the default bound is the fix
    assert until(ready, clock=clock, sleep=clock.sleep) == "running"
    assert clock.now >= ready_at


def test_a_wait_that_never_holds_says_what_it_waited_for():
    clock = _Clock()
    with pytest.raises(AssertionError) as caught:
        until(lambda: False, timeout=1.0, what="the job to report running",
              clock=clock, sleep=clock.sleep)
    message = str(caught.value)
    assert "the job to report running" in message, message
    assert "1s" in message, message


def test_a_predicate_that_raises_is_early_not_broken_and_is_reported():
    """A registry file that does not exist yet is the state being waited for."""
    clock = _Clock()
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise FileNotFoundError("no exit file yet")
        return True

    assert until(flaky, timeout=20.0, clock=clock, sleep=clock.sleep) is True
    assert calls["n"] == 3


def test_the_default_bound_is_far_above_a_loaded_start():
    """The number itself is the fix: 5s was the expected time, not a bound."""
    import waiting
    assert waiting.DEFAULT_TIMEOUT_S >= 15, waiting.DEFAULT_TIMEOUT_S
