"""A Retry-After header is data from a server, and "nan" and "inf" are floats.

The four-deploy hang: `Retry-After: nan` parsed without error, rode in as a
rate-limit wait, and became asyncio.sleep(nan) - which is call_later(nan), a
NaN timer. A NaN handle breaks heapq's ordering, so every timer in the process
stops while the loop keeps draining callbacks. `inf` is quieter and just as
wrong: it parks the task for the life of the process. Neither is a wait, and
neither may reach the scheduler (main 12-16).
"""

from solus.llm import _retry_after_secs
from solus.agent import _retry_after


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
