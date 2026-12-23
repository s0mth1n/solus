"""A provider that refuses the key is not the network failing.

The question these answer, one per clause: when a provider answers 401, 402,
403-with-quota, 503, 400 or a context overflow, does the reader end up looking
at the key or at the network?

The OpenAI-compatible path already splits them at the raise site. The native
Anthropic path special-cased only 429 and sent every other non-200 to
_BadResponse, which the chain counts as a 5xx: a rejected key was retried once
in place, benched on the 5xx cooldown, and the turn's reason read
"_BadResponse: ..." instead of "bad API key, disabled". A 400 that said the
prompt was too long became a server error too, so the caller never trimmed and
retried - the one case where the class decides what the product does next.

Each test names the clause it pins. Disabling that clause reds its own test
and nothing else, except the two that read the 401 clause (the raise site and
the chain's reason for it).
"""
import asyncio
import os
from datetime import datetime, timezone

from clockpin import pin_clock

from stick.config import Config, Provider
from stick.llm import (AllProvidersDown, LLM, _AuthError, _BadResponse,
                       _BillingError, _ContextTooLong, _RequestError,
                       _ServerError)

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


def _llm(tmp_path, resp, native=True):
    p = Provider(name="native", base_url="https://api.anthropic.com/v1",
                 api_key_env="K_NATIVE", model="claude-x")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                 data_dir=str(tmp_path), anthropic_native=native)
    llm = LLM(cfg)
    llm._client = _Client(resp)
    return llm, p


def _call(tmp_path, resp):
    llm, p = _llm(tmp_path, resp)
    try:
        asyncio.run(llm._call_anthropic(
            p, [{"role": "user", "content": "hi"}], None, 64))
    except Exception as e:                      # noqa: BLE001 - the class is
        return e                                # what the test is about
    raise AssertionError("the call was expected to fail")


def test_a_rejected_key_on_the_native_path_is_a_bad_key(tmp_path):
    e = _call(tmp_path, _Resp(401, '{"error": {"message": "invalid x-api-key"}}'))
    assert isinstance(e, _AuthError), type(e).__name__


def test_a_402_on_the_native_path_is_billing(tmp_path):
    e = _call(tmp_path, _Resp(402, '{"error": {"message": "credits exhausted"}}'))
    assert isinstance(e, _BillingError), type(e).__name__


def test_a_403_that_says_quota_on_the_native_path_is_billing(tmp_path):
    """The compatible path reads the body for quota before calling it a key:
    a spent account is not a wrong key, and the two get different cooldowns."""
    e = _call(tmp_path, _Resp(403, '{"error": {"message": "insufficient_quota"}}'))
    assert isinstance(e, _BillingError), type(e).__name__


def test_a_503_on_the_native_path_is_a_server_error_with_its_wait(tmp_path):
    e = _call(tmp_path, _Resp(503, "overloaded", {"retry-after": "30"}))
    assert isinstance(e, _ServerError), type(e).__name__
    assert e.status == 503, e.status
    assert e.retry_after == 30, e.retry_after


def test_a_400_on_the_native_path_is_a_permanent_request_error(tmp_path):
    e = _call(tmp_path, _Resp(
        400, '{"error": {"message": "invalid_request_error: max_tokens"}}'))
    assert isinstance(e, _RequestError), type(e).__name__


def test_a_413_on_the_native_path_is_a_permanent_request_error(tmp_path):
    """Too large is not transient: as a _BadResponse it was benched for the
    5xx cooldown and retried, on a request that will never fit."""
    e = _call(tmp_path, _Resp(413, '{"error": {"message": "request too large"}}'))
    assert isinstance(e, _RequestError), type(e).__name__


def test_a_context_overflow_on_the_native_path_is_still_context_too_long(
        tmp_path):
    """The chain re-raises this one so the caller trims and retries. As a
    _BadResponse it was a 5xx: the key was benched and the turn died instead."""
    e = _call(tmp_path, _Resp(
        400, '{"error": {"message": "prompt is too long: maximum context"}}'))
    assert isinstance(e, _ContextTooLong), type(e).__name__


def test_a_native_key_rejection_disables_the_provider_as_a_bad_key(tmp_path):
    """The reader-facing half: the reason on the box says the key is wrong.

    And it costs one request. Swallowed at the native call site, the same bad
    key was spent a second time on the compatible route, which is how the
    reason came out right by accident.
    """
    llm, p = _llm(tmp_path, _Resp(401, '{"error": {"message": "bad key"}}'))
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}]))
        raise AssertionError("expected the chain to give up")
    except AllProvidersDown as e:
        said = str(e)
    assert "bad API key" in llm._down_reason.get("native", ""), \
        llm._down_reason
    assert "rate" not in said.lower(), said
    assert len(llm._client.calls) == 1, llm._client.calls
    assert "native" not in llm._no_native, llm._no_native


def test_a_native_rate_limit_keeps_the_wait_the_provider_asked_for(
        tmp_path, monkeypatch):
    """The 429 body work was unreachable: the call site swallowed the class
    and retried the compatible way, so the wait never reached the chain.

    PINNED (#392, 12-21): it read the real clock, so "daily cap" in the
    reason was red for the last hour of every UTC day - the classification
    came from the size of the wait, which shrinks towards midnight. The pin
    is 23:30Z, the hour it used to fail in.
    """
    pin_clock(monkeypatch, datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc))
    llm, p = _llm(tmp_path, _Resp(
        429, '{"error": {"message": "free-models-per-day"}}'))
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}]))
        raise AssertionError("expected the chain to give up")
    except AllProvidersDown as e:
        said = str(e)
    assert "daily cap" in llm._down_reason.get("native", ""), \
        llm._down_reason
    assert "native" not in llm._no_native, llm._no_native
    assert len(llm._client.calls) == 1, llm._client.calls
    assert "rate" in said.lower() or "429" in said.lower(), said


def test_a_native_context_overflow_reaches_the_caller_that_trims(tmp_path):
    """_ContextTooLong is the one failure the chain re-raises so the caller
    can trim and resend. Swallowed, the turn was spent on a compatible call
    that hit the same wall."""
    llm, p = _llm(tmp_path, _Resp(
        400, '{"error": {"message": "prompt is too long: maximum context"}}'))
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}]))
        raise AssertionError("expected the context error")
    except _ContextTooLong:
        pass
    assert "native" not in llm._no_native, llm._no_native
    assert len(llm._client.calls) == 1, llm._client.calls
