"""No user-facing line promises a time the code cannot keep.

He waits on a promise. "In a moment", "in a bit", "give it a minute", "try
again in a few minutes" are claims about the clock that nothing enforces, so
when the work takes four minutes the sentence was simply false - the same
class as a duration that reads zero. prompts.py already tells the model
"never time estimates"; these strings were the code contradicting its own
prompt.

The rule: a line either states what is actually known, or it does not
mention time. What stays is listed in the commit message with what computes
it: a Retry-After interval, a timeout that fired, a measured age, a due time
it actually set.
"""
import datetime as _dt
import os
import re
from email.utils import format_datetime

import httpx

from solus import agent as A
from solus import gauth


SRC = os.path.join(os.path.dirname(__file__), "..", "solus")


def _src(name):
    return open(os.path.join(SRC, name)).read()


def test_the_vision_failure_does_not_invent_a_wait():
    """The source-wide half. The per-path half lives with the lanes that
    produce these lines (test_photo_to_doc, test_photo_multipage): a rule
    enforced only on strings is missed at the next path, which is how the same
    sentence arrived three times on three paths on 12-16."""
    src = _src("agent.py")
    assert "Try again in a few minutes" not in src
    assert not re.search(r"(?i)try again in a few", src)
    assert not re.search(r"(?i)in a (few|couple of) (minutes?|seconds?|moments?)",
                         src)


def test_the_rate_limit_line_keeps_only_the_computed_wait():
    src = _src("agent.py")
    assert "Trying again in a moment." not in src
    assert 'is still rate-limited, back in {human}.' in src


def test_the_two_error_lines_state_what_happened_and_no_time():
    assert A._human_error("429 rate limit") == \
        "All the free models are rate-limited right now"
    assert A._human_error("connection timeout") == \
        "The network dropped; say it again"
    for line in (A._human_error("429 rate limit"),
                 A._human_error("network unreachable")):
        assert not re.search(r"(?i)moment|minute|second|soon|shortly", line)


def test_the_download_line_asks_again_without_a_time():
    src = _src("agent.py")
    assert "in a bit and I'll send it" not in src
    assert "it again and I'll send it." in src


def test_google_429_states_the_interval_google_asked_for():
    r = httpx.Response(429, headers={"retry-after": "30"},
                       json={"error": {"code": 429,
                                       "status": "RESOURCE_EXHAUSTED",
                                       "message": "quota"}})
    line = gauth._refusal(r)
    assert "It asked for 30 seconds." in line, line
    assert "minute" not in line.lower()


def test_google_429_without_the_header_says_nothing_about_time():
    r = httpx.Response(429, json={"error": {"code": 429, "message": "quota"}})
    line = gauth._refusal(r)
    assert line == "Google is rate limiting this account right now (429).", line


def test_the_retry_after_reader_handles_both_forms():
    assert gauth._retry_after_s(
        httpx.Response(429, headers={"retry-after": "45"})) == 45
    assert gauth._retry_after_s(httpx.Response(429)) == 0
    assert gauth._retry_after_s(
        httpx.Response(429, headers={"retry-after": "soon"})) == 0
    later = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=90)
    got = gauth._retry_after_s(
        httpx.Response(429, headers={"retry-after": format_datetime(later)}))
    assert 80 <= got <= 91, got


def test_the_token_endpoint_line_drops_the_wait():
    src = _src("gauth.py")
    assert "Try again in a moment." not in src


def test_the_google_timeout_lines_keep_the_real_number_only():
    src = _src("tools.py")
    assert "so nothing was read. Try again in a minute." not in src
    assert "so the draft was not saved. Try again in a minute." not in src
    assert "Google did not answer within {n:g} seconds, so nothing was " \
        in src


def test_the_mechanism_lines_are_left_alone():
    """"It goes as soon as the channel answers" is about the queue, not the
    clock: the delivery loop does flush when the channel comes back, so it
    tells him what is happening without claiming a duration."""
    src = _src("agent.py")
    assert "soon as the channel answers." in src
