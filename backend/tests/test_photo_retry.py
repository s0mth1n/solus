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
