"""A 429's body is the reason, on both provider paths.

Gate 7, 12-17: the OpenAI-compatible path parsed the 429 body for a daily-cap
slug and the native Anthropic path read only the Retry-After header. A
provider that says "free-models-per-day" in the body and sends no header was
therefore reported as a short wait - "429 for 60s" - instead of the cap that
is the reason, which is a number he can do nothing about.

The body is classified at the raise site now, where it still exists, and the
consumer only reads the number. Nothing in the tree pinned the per-minute
case from a produced reason either, so both arms are pinned here.
"""

import asyncio
import os
from datetime import datetime, timezone

from clockpin import pin_clock

from solus.config import Config, Provider
from solus.llm import LLM, _RateLimited

os.environ.setdefault("K_NATIVE", "test-key")


class _Resp:
    def __init__(self, status, text="", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}

    def json(self):
        return {}


class _Client:
    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    async def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.resp


def _llm(tmp_path, resp):
    p = Provider(name="native", base_url="https://api.anthropic.com/v1",
                 api_key_env="K_NATIVE", model="claude-x")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                 data_dir=str(tmp_path))
    llm = LLM(cfg)
    llm._client = _Client(resp)
    return llm, p


def _call(llm, p):
    return asyncio.run(llm._call_anthropic(
        p, [{"role": "user", "content": "hi"}], None, 64))


def test_a_headerless_daily_cap_is_a_day_wait(tmp_path, monkeypatch):
    """A day cap's wait is day-scale, not a minute.

    PINNED (#392, 12-21) at 12:00Z, mid-day, where the day has 43200s left:
    this read the real clock, so its `> 3600` was true for 23 hours a day and
    false in the last one. The last hour is not this test's claim - there the
    day genuinely has minutes left, and the classification is what has to
    hold; test_failure_paths.py::test_a_day_cap_is_named_as_one_at_2330Z
    pins that case.
    """
    pin_clock(monkeypatch, datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc))
    llm, p = _llm(tmp_path, _Resp(
        429, '{"error": {"message": "Rate limit exceeded: free-models-per-day"}}'))
    try:
        _call(llm, p)
        raise AssertionError("expected a rate limit")
    except _RateLimited as e:
        assert e.retry_after > 3600, e.retry_after


def test_a_per_minute_429_is_still_a_short_wait(tmp_path):
    llm, p = _llm(tmp_path, _Resp(
        429, '{"error": {"message": "Rate limit reached for requests"}}',
        {"retry-after": "43"}))
    try:
        _call(llm, p)
        raise AssertionError("expected a rate limit")
    except _RateLimited as e:
        assert 0 < e.retry_after <= 60, e.retry_after
