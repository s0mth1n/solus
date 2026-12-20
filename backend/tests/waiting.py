"""Wait for a state, not for a duration.

Three tests in this suite went red only under `-n 4` on the runner, and they
had the same shape: a wait calibrated on an idle box. A `deadline = time.time()
+ 5` around a process appearing, a `time.sleep(0.3)` after a SIGKILL, an
`assert took < 2.0` around a stop. On a loaded runner the state the test wanted
had not arrived yet, so the test measured the machine instead of the product.

`until` is the wait those sites should have used: it polls the state itself,
with a bound far enough above the real time that only a real failure reaches
it, and it says what it was waiting for when it does.

A bound is still a wall clock - there is no escaping that when the thing being
waited for is a process. The difference that matters is between a bound that
IS the expected duration (5s for a start that takes 40ms) and a bound that is
a hundred times it: the first fails when the box is busy, the second fails when
the product is broken.

The clock and the sleep are arguments so that a test of `until` runs in no
time at all, and so that a caller with an injected clock gets a wait that moves
with it.
"""
from __future__ import annotations

import time

# far above any real start or death on a loaded runner, far below the timeouts
# the product itself uses (30s for a command, 3s for a stop grace), so a wait
# that is slow because the product is broken still fails.
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_INTERVAL_S = 0.02


def until(predicate, *, timeout=DEFAULT_TIMEOUT_S, interval=DEFAULT_INTERVAL_S,
          what="the condition", clock=time.monotonic, sleep=time.sleep):
    """Return the first truthy value of `predicate`, or fail naming `what`.

    The predicate is called until it returns something truthy. A predicate that
    raises counts as "not yet" and its last exception is kept for the failure
    message: the states these waits ask about are read out of files and
    registries that may not exist yet, and "not written yet" is exactly the
    thing being waited for.
    """
    started = clock()
    last_error = None
    while True:
        try:
            value = predicate()
        except Exception as exc:          # not yet is not an error, it is early
            last_error = exc
            value = None
        if value:
            return value
        if clock() - started > timeout:
            detail = f" (last error: {last_error!r})" if last_error else ""
            raise AssertionError(
                f"waited {timeout:g}s for {what} and it never held{detail}")
        sleep(interval)
