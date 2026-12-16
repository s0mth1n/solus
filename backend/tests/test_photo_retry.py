"""One more ask on a provider error, then the plain line.

Measured 12-16 on one photograph, fifteen runs: four failed, spread across
every size, on the first attempt, with the cooldown table empty. So the
provider errors on the vision call now and then and the next ask usually
works - the receipt lane already waits once and asks again, while the photo
turn gave up after a single call and told him to try later.

What is pinned here: a photo turn that hits a provider error asks once more
and answers from the second call; a turn that fails twice says the plain line
and stops; a text turn is unchanged; and a refusal (a picture no model can be
shown) is never retried.
"""

import asyncio

import httpx

from test_core import make_app


def _ok(content):
    return httpx.Response(200, json={
        "choices": [{"message": {"content": content},
                     "finish_reason": "stop"}],
        "usage": {"total_tokens": 5}})


def _wired(tmp_path, handler):
    app, srv = make_app(tmp_path, [{"content": "unused"}])
    app._extra_tools = []
    app._wire_modules()
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    calls = []

    def h(request):
        calls.append(1)
        return handler(len(calls))
    app.llm._client = httpx.AsyncClient(transport=httpx.MockTransport(h))
    return app, srv, calls


def _photo_turn(app, tmp_path, text="what does this page say?", mid=-11,
                data=None):
    from test_core import _tiny_png
    p = tmp_path / "photo.png"
    p.write_bytes(data if data is not None else _tiny_png(400, 300))
    asyncio.run(app.handle({"text": text, "message_id": mid,
                            "source": "app",
                            "photo_file_id": "app:" + str(p)}))


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_provider_error_is_asked_once_more_and_the_photo_is_read(tmp_path):
    app, srv, calls = _wired(
        tmp_path,
        lambda n: httpx.Response(500, text="boom") if n == 1
        else _ok("The page says: invoice 4471, total 12,480.00."))
    _photo_turn(app, tmp_path)
    said = " ".join(_texts(app)).lower()
    assert "invoice 4471" in said, said
    assert "couldn't read that image" not in said, said
    assert len(calls) == 2, calls
    srv.stop()


def test_two_failures_give_the_plain_line_and_stop(tmp_path):
    app, srv, calls = _wired(
        tmp_path, lambda n: httpx.Response(500, text="boom"))
    _photo_turn(app, tmp_path)
    said = " ".join(_texts(app)).lower()
    assert "couldn't read that image this time" in said, said
    # the sentence has to be true (12-16): the provider failed, not the model,
    # and the photo was fine - the old line named the model and told him to
    # describe an image that was fine, and it claimed no interval either way
    assert "not your photo" in said, said
    assert "model" not in said, said
    assert "send it again" in said, said
    assert "try again in a few minutes" not in said, said
    # TWO CALLS PER PHOTO, TOTAL, across the turn's retry and the chain's own
    # in-place round: the cap is spent where the request is made, so the two
    # layers cannot multiply. A photo that fails twice ends here.
    assert len(calls) == 2, calls
    srv.stop()


def test_a_picture_no_model_can_be_shown_is_not_retried(tmp_path):
    app, srv, calls = _wired(tmp_path, lambda n: _ok("should not be asked"))
    _photo_turn(app, tmp_path, data=b"not an image at all")
    said = " ".join(_texts(app))
    assert "picture" in said or "isn't" in said, said
    assert not calls, calls
    srv.stop()


def test_a_text_turn_is_unchanged(tmp_path):
    app, srv, calls = _wired(
        tmp_path, lambda n: _ok("Sure - here is the answer."))
    asyncio.run(app.handle({"text": "hello", "message_id": -12,
                            "source": "app"}))
    assert "here is the answer" in " ".join(_texts(app)).lower()
    assert len(calls) == 1, calls
    srv.stop()


def test_the_chain_cannot_spend_more_than_two_calls_for_one_photo(tmp_path):
    """The cap lives in the chain, where the count is visible: even the
    chain's own in-place retry cannot take a third call for one photo."""
    import pytest
    from solus.llm import vision_budget, VisionUnavailable
    app, srv = make_app(tmp_path, [{"content": "unused"}])
    app._extra_tools = []
    app._wire_modules()
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    calls = []

    def h(request):
        calls.append(1)
        return httpx.Response(500, text="boom")
    app.llm._client = httpx.AsyncClient(transport=httpx.MockTransport(h))

    async def _go():
        with vision_budget(2):
            with pytest.raises(VisionUnavailable):
                await app.llm.chat([{"role": "user", "content": "x"}],
                                   needs_vision=True)
    asyncio.run(_go())
    assert len(calls) == 2, calls
    srv.stop()


def test_a_text_turn_is_not_capped(tmp_path):
    """The budget is for photos: a text turn keeps the chain's own retries."""
    from solus.llm import vision_budget
    app, srv = make_app(tmp_path, [{"content": "unused"}])
    app._extra_tools = []
    app._wire_modules()
    calls = []

    def h(request):
        calls.append(1)
        return httpx.Response(500, text="boom")
    app.llm._client = httpx.AsyncClient(transport=httpx.MockTransport(h))

    async def _go():
        from solus.llm import _VISION_BUDGET
        with vision_budget(2):
            try:
                await app.llm.chat([{"role": "user", "content": "x"}])
            except Exception:
                pass
            # the photo budget is untouched by a turn that carries no image
            assert _VISION_BUDGET.get()[0] == 2, _VISION_BUDGET.get()
    asyncio.run(_go())
    srv.stop()


def test_a_vision_failure_records_why_it_failed(tmp_path):
    """Live 12-17: a real photo failed twice on the box and the trace said
    "turn_vision_failed photo=true retried=true" and nothing else - no
    provider, no status, no error text - so the failure had to be debugged
    twice. The line has to carry all three."""
    import json
    app, srv, calls = _wired(
        tmp_path, lambda n: httpx.Response(500, text="boom"))
    _photo_turn(app, tmp_path)
    log = open(app._log_path, encoding="utf-8").read()
    lines = [ln for ln in log.splitlines() if '"turn_vision_failed"' in ln]
    assert lines, log[-1200:]
    rec = json.loads(lines[-1])
    assert rec.get("provider"), rec
    assert "500" in str(rec.get("status") or "") + str(rec.get("error") or ""), rec
    assert rec.get("error"), rec
    srv.stop()


def test_a_413_is_not_retried_and_says_the_file_was_refused(tmp_path):
    """A 4xx on the image path cannot succeed on a second ask. Retrying it
    turns a fast failure into a slow one and ends in the same sentence, and
    "I could not read that image" is not actionable for him."""
    app, srv, calls = _wired(
        tmp_path, lambda n: httpx.Response(413, text="payload too large"))
    _photo_turn(app, tmp_path)
    said = " ".join(_texts(app)).lower()
    assert len(calls) == 1, calls                 # no blind retry
    assert "would not take the file" in said, said
    assert "couldn't read that image this time" not in said, said
    srv.stop()


def test_a_retry_after_is_waited_not_flattened_to_one_second(tmp_path):
    """The server said 3 seconds; the retry happens after 3, not after the
    1.0s floor the old code always used because VisionBusy was never raised."""
    import time as _t
    stamps = []

    def h(request):
        stamps.append(_t.time())
        return (httpx.Response(503, text="busy", headers={"Retry-After": "3"})
                if len(stamps) == 1 else _ok("The page says 4471."))

    app, srv, calls = _wired(tmp_path, h)
    _photo_turn(app, tmp_path)
    assert len(calls) == 2, calls
    # the chain has its own 2-5s jittered retry, so this is a floor, not the
    # exact number: the point is that the 1.0s path is not the only wait
    assert stamps[1] - stamps[0] >= 2.0, stamps[1] - stamps[0]
    srv.stop()


def test_the_failure_kind_comes_from_the_provider_answer():
    """The classification itself, without a turn around it: a 413 cannot
    succeed on a second ask, a 503 carries the wait the server asked for, and
    a 429 is a wait too."""
    from solus.llm import (VisionBusy, VisionRefused, vision_failure,
                           _RequestError, _ServerError)
    refused = vision_failure("p", _RequestError("p 413: too large", status=413))
    assert isinstance(refused, VisionRefused) and refused.status == 413
    busy = vision_failure("p", _ServerError("p 503", status=503, retry_after=3))
    assert isinstance(busy, VisionBusy) and busy.wait == 3.0
    slow = vision_failure("p", _ServerError("p 502", status=502, retry_after=30))
    assert isinstance(slow, VisionBusy) and slow.wait == 30.0


def test_a_long_retry_after_is_not_waited_inside_the_turn(tmp_path):
    """Thirty seconds is longer than a photo turn should spend waiting. The
    chain still spends its own two calls, but the turn does not sit on a
    thirty-second sleep: he has the line inside a few seconds."""
    import time as _t
    t0 = _t.time()
    app, srv, calls = _wired(
        tmp_path, lambda n: httpx.Response(503, text="busy",
                                           headers={"Retry-After": "30"}))
    _photo_turn(app, tmp_path)
    elapsed = _t.time() - t0
    said = " ".join(_texts(app)).lower()
    assert elapsed < 12, elapsed                  # not a 30s wait
    assert len(calls) <= 2, calls                 # the chain's own round only
    # a server that asked for 30s is busy, not a broken reader, and failing
    # the photo here would tell him the product cannot read his picture
    assert "image reader is busy" in said, said
    assert "couldn't read that image this time" not in said, said
    srv.stop()


def test_an_echoing_provider_cannot_put_the_photo_in_the_log(tmp_path):
    """A provider that echoes the request on a 400 puts the image in the
    message as base64. The log line must not carry it: this is the failure
    the log exists to surface, so the two meet by construction."""
    import base64 as _b64
    import json as _json
    payload = _b64.b64encode(bytes(range(256)) * 8).decode()   # ~2.7 KB
    echo = ("Invalid image data: data:image/png;base64," + payload)
    app, srv, calls = _wired(tmp_path, lambda n: httpx.Response(400, text=echo))
    _photo_turn(app, tmp_path)
    log = open(app._log_path, encoding="utf-8").read()
    assert payload[:120] not in log, "the image's encoded bytes reached the log"
    assert "base64," + payload[:40] not in log
    recs = [_json.loads(ln) for ln in log.splitlines()
            if '"turn_vision' in ln]
    assert recs, log[-800:]
    # the payload is gone and the line says something was taken out of it:
    # either the shared redactor or this path's own scrub can be the one that
    # catches it, but one of them must
    for r in recs:
        assert len(str(r.get("error", ""))) < 200, r
        assert ("[redacted]" in str(r.get("error", ""))
                or "<removed>" in str(r.get("error", ""))), r
    srv.stop()


def test_the_failure_detail_is_scrubbed_before_it_is_returned():
    """The trace redacts what it is given, but _vision_failure() hands the
    text to whoever calls it, so the scrub has to happen here: this asserts
    on the dict itself, not on the log."""
    from solus.agent import _vision_failure
    from solus.llm import VisionRefused
    import base64 as _b64
    payload = _b64.b64encode(bytes(range(256)) * 4).decode()
    cause = Exception("Invalid image data: data:image/png;base64," + payload)
    exc = VisionRefused("p", status=400, detail="x")
    exc.__cause__ = cause
    exc.attempts = {"p": "400: data:image/png;base64," + payload}
    out = _vision_failure(exc)
    blob = " ".join(str(v) for v in out.values())
    assert payload[:80] not in blob, blob[:200]
    assert "<removed>" in blob, blob[:200]


def test_the_first_provider_failure_is_recorded_on_its_own(tmp_path):
    """The final line alone is not the diagnosis: the attempt=1 record has to
    exist, or deleting it leaves everything green."""
    import json as _json
    app, srv, calls = _wired(
        tmp_path, lambda n: httpx.Response(500, text="boom"))
    _photo_turn(app, tmp_path)
    log = open(app._log_path, encoding="utf-8").read()
    first = [_json.loads(ln) for ln in log.splitlines()
             if '"turn_vision_error"' in ln]
    assert first, log[-800:]
    assert first[0].get("attempt") == 1, first[0]
    assert first[0].get("provider"), first[0]
    assert "500" in str(first[0].get("error") or "") + \
        str(first[0].get("status") or ""), first[0]
    srv.stop()


def test_a_429_with_a_long_retry_after_says_the_reader_is_busy(tmp_path):
    """A provider that asks for thirty seconds is busy, not broken. He must
    not hear "I couldn't read that image": the photo was fine and waiting
    would have helped."""
    app, srv, calls = _wired(
        tmp_path, lambda n: httpx.Response(429, text="slow down",
                                           headers={"Retry-After": "30"}))
    _photo_turn(app, tmp_path)
    said = " ".join(_texts(app)).lower()
    assert "image reader is busy" in said, said
    assert "couldn't read that image this time" not in said, said
    assert len(calls) <= 2, calls
    srv.stop()


def test_a_429_with_a_short_retry_after_is_waited_then_answered(tmp_path):
    import time as _t
    stamps = []

    def h(request):
        stamps.append(_t.time())
        return (httpx.Response(429, text="slow down", headers={"Retry-After": "3"})
                if len(stamps) == 1 else _ok("The page says 4471."))

    app, srv, calls = _wired(tmp_path, h)
    _photo_turn(app, tmp_path)
    said = " ".join(_texts(app)).lower()
    assert "4471" in said, said
    assert len(calls) == 2, calls
    assert stamps[1] - stamps[0] >= 2.0, stamps[1] - stamps[0]
    srv.stop()
