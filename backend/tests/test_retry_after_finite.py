"""A Retry-After header is data from a server, and "nan" and "inf" are floats.

The four-deploy hang: `Retry-After: nan` parsed without error, rode in as a
rate-limit wait, and became asyncio.sleep(nan) - which is call_later(nan), a
NaN timer. A NaN handle breaks heapq's ordering, so every timer in the process
stops while the loop keeps draining callbacks. `inf` is quieter and just as
wrong: it parks the task for the life of the process. Neither is a wait, and
neither may reach the scheduler (main 12-16).
"""

from stick.llm import _retry_after_secs
from stick.agent import _retry_after


class _Resp:
    def __init__(self, **headers):
        self.headers = headers


BAD = ("nan", "NaN", "inf", "-inf", "Infinity", "1e999")


def test_a_nan_or_infinite_retry_after_is_not_a_wait():
    for raw in BAD:
        assert _retry_after_secs(_Resp(**{"retry-after": raw})) == 0.0, raw


def test_a_nan_or_infinite_site_retry_after_is_refused():
    for raw in BAD:
        got = _retry_after(_Resp(**{"retry-after": raw}))
        assert got is None or got == 0.0, (raw, got)


def test_a_real_retry_after_still_passes_through():
    assert _retry_after_secs(_Resp(**{"retry-after": "7"})) == 7.0
    assert _retry_after(_Resp(**{"retry-after": "7"})) == 7.0


def test_a_nan_quota_reset_header_is_skipped_not_returned():
    assert _retry_after_secs(
        _Resp(**{"x-ratelimit-reset": "nan"})) == 0.0


# ---- the second gate: the sleep boundary itself ----

def test_the_boundary_turns_a_broken_wait_into_no_wait():
    from stick.llm import finite_wait
    assert finite_wait(float("nan")) == 0.0
    assert finite_wait(float("inf")) == 0.0
    assert finite_wait(float("-inf")) == 0.0
    assert finite_wait(-5) == 0.0
    assert finite_wait(7) == 7.0
    assert finite_wait("7") == 7.0


def test_a_nan_wait_creates_no_timer_at_all():
    """The bug is a timer that exists with a broken when, so the test asserts
    the absence of the timer rather than the presence of a corrected number:
    sleep(0) yields without scheduling anything, sleep(nan) leaves a NaN
    handle in _scheduled that stops every other timer in the process."""
    import asyncio
    from stick.llm import finite_wait

    async def go():
        loop = asyncio.get_running_loop()
        assert not loop._scheduled
        await asyncio.sleep(finite_wait(float("nan")))
        assert not loop._scheduled, "a NaN wait left a timer behind"
        await asyncio.sleep(finite_wait(float("inf")))
        assert not loop._scheduled, "an infinite wait left a timer behind"

    asyncio.run(go())


def test_a_clamped_wait_is_still_not_a_wait_when_the_clamp_meets_nan():
    """min and max do not tame a NaN, they pass it: min(nan, 8.0) is nan and
    max(nan, 1.0) is nan, because both return the first argument when the
    comparison is false. So a wait that was clamped twice on the way in can
    still arrive at asyncio.sleep as a NaN - the clamp reads like a guard and
    is not one (main 12-16)."""
    from stick.llm import finite_wait
    clamped = min(max(float("nan"), 1.0), 8.0)
    assert clamped != clamped, "the clamps were expected to pass the NaN"
    assert finite_wait(clamped) == 0.0


def test_the_validator_itself_refuses_what_is_not_a_wait():
    """The only test that fails when this specific guard is removed.

    The seven above pass through more than one door: agent._retry_after calls
    the same validator, and the clamp sites refuse nan on their own, so a
    mutation that deletes the guard inside _finite_secs leaves them green and
    the evidence blind - the file stops telling you the guard is still there.
    Redundancy is good for him and bad for the evidence, which is why this test
    exists alongside them rather than instead of them (main 12-16)."""
    from stick.llm import _finite_secs

    for raw in (float("nan"), float("inf"), float("-inf"),
                "nan", "inf", "-inf", "1e999"):
        assert _finite_secs(raw) is None, raw
    assert _finite_secs(None) is None
    assert _finite_secs("not a number") is None
    assert _finite_secs(7) == 7.0
    assert _finite_secs("7") == 7.0
    assert _finite_secs(-5) == -5.0     # finite: the caller clamps it to zero
