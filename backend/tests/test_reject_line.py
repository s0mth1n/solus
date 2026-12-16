"""A refused request is not a rate limit, and it names no wait.

Measured 12-16: an unknown model name went to the gateway and came back

    HTTP 404  "404 page not found"

That body matched _RETIRED_MARK (a bare "not found"), so the chain benched
the entry for 86400s, the wait for the turn was read off that bench, and he
was told "no-such-vision-model-xyz is still rate-limited, back in about 1440
min". 1440 minutes is the bench wearing the wrong name: nothing was
rate-limited and nothing would free up.

What is pinned here: a permanent rejection carries no wait and is marked
permanent; the line he reads says the request was rejected, with the
provider's own words, and promises no time; and a genuine 429 still produces
a rate-limit wait, because removing the whole notion of a wait would be the
other bug.
"""
import asyncio

import httpx
import pytest

from solus.llm import AllProvidersDown
from test_core import make_app


def _app(tmp_path, handler):
    app, srv = make_app(tmp_path, [{"content": "unused"}])
    app._extra_tools = []
    app._wire_modules()
    app.llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return app, srv


def _chat(app):
    return asyncio.run(app.llm.chat([{"role": "user", "content": "hi"}]))


def test_an_unknown_model_is_a_rejection_with_no_wait(tmp_path):
    app, srv = _app(tmp_path, lambda r: httpx.Response(
        404, text="404 page not found"))
    try:
        with pytest.raises(AllProvidersDown) as exc:
            _chat(app)
    finally:
        srv.stop()
    e = exc.value
    assert getattr(e, "permanent", False) is True, e
    assert e.retry_after == 0.0, e.retry_after
    assert "404 page not found" in (e.reason or ""), e.reason


def test_the_line_says_rejected_and_names_no_time():
    from solus.agent import _reject_line
    line = _reject_line("nvidia/no-such-vision-model-xyz",
                        "nim 404: 404 page not found")
    assert line.startswith("no-such-vision-model-xyz rejected"), line
    assert "404 page not found" in line, line
    for bad in ("rate", "min", "back in", "frees up"):
        assert bad not in line.lower(), (bad, line)


def test_a_real_rate_limit_still_names_a_wait(tmp_path):
    app, srv = _app(tmp_path, lambda r: httpx.Response(
        429, text="slow down", headers={"retry-after": "42"}))
    try:
        with pytest.raises(AllProvidersDown) as exc:
            _chat(app)
    finally:
        srv.stop()
    e = exc.value
    assert getattr(e, "permanent", False) is False, e
    assert e.retry_after > 0, e.retry_after


def test_the_retired_marker_still_matches_a_retired_model():
    from solus.llm import _RETIRED_MARK
    assert _RETIRED_MARK.search("The model foo/bar was retired on 12-01")
    assert _RETIRED_MARK.search("no such model: foo/bar")
    assert not _RETIRED_MARK.search("404 page not found")


def test_a_retired_model_is_benched_but_a_generic_404_is_not(tmp_path):
    app, srv = _app(tmp_path, lambda r: httpx.Response(
        404, text="The model foo/bar was retired on 12-01"))
    try:
        with pytest.raises(AllProvidersDown) as exc:
            _chat(app)
        benched = dict(app.llm._down_until)
    finally:
        srv.stop()
    assert benched, "a retired model is a cooldown, not a retry loop"
    assert exc.value.retry_after == 0.0, "the bench is never a wait he reads"
