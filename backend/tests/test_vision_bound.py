"""A photo turn that cannot be read says so quickly, and says something true.

Measured 12-16 on a real provider: a receipt with no total line, asked for its
total, held the turn for 39.9s - one retry, a one-second wait between - and
then told him "the model that reads images returned an error. Describe it".
The time was spent inside the provider call and the sentence was wrong twice:
it named the model when the provider failed, and it told him to describe an
image that was fine.

So: the vision call is bounded (VISION_ANSWER_S), a stall is not retried, and
the line he gets says the read failed, that his photo is not the problem, and
what to do next.
"""

import io
import time

import pytest
from PIL import Image

import solus.agent as A
from test_core import make_app, run, wait_for_text


def _png() -> bytes:
    im = Image.new("RGB", (240, 320), "white")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _wired(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()

    async def file_bytes(fid):
        return _png()

    app.tg.file_bytes = file_bytes
    return app, srv


def _photo_turn(app, text="What is the total on this receipt?"):
    async def go():
        await app._route({"photo_file_id": "r.png", "text": text,
                          "message_id": 1})
        return await wait_for_text(app, wait=20.0)
    return run(go())


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_stalled_vision_call_is_bounded(tmp_path, monkeypatch):
    """The 40-second turn: the provider stalls, the bound fires, he is told
    the truth instead of waiting for the error."""
    monkeypatch.setattr(A, "VISION_ANSWER_S", 0.5)
    app, srv = _wired(tmp_path, [{"delay": 3.0, "content": "too late"}])
    t0 = time.monotonic()
    assert _photo_turn(app) is True
    took = time.monotonic() - t0
    assert took < 2.5, f"the bound did not fire: {took:.1f}s"
    assert _texts(app)[-1] == app._vision_failed_line()
    srv.stop()


def test_a_stall_is_not_retried(tmp_path, monkeypatch):
    """A second twenty seconds is the same hang, not a second chance."""
    monkeypatch.setattr(A, "VISION_ANSWER_S", 0.5)
    app, srv = _wired(tmp_path, [{"delay": 3.0, "content": "too late"},
                                 {"content": "second ask"}])
    assert _photo_turn(app) is True
    assert len(srv.requests) == 1, len(srv.requests)
    srv.stop()


def test_the_line_is_true_about_who_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "VISION_ANSWER_S", 0.5)
    app, srv = _wired(tmp_path, [{"delay": 3.0, "content": "too late"}])
    assert _photo_turn(app) is True
    line = _texts(app)[-1]
    low = line.lower()
    assert "model" not in low            # the provider failed, not the model
    assert "describe it" not in low      # the photo was fine
    assert "not your photo" in low       # say so
    assert "send it again" in low        # and give him a next step
    srv.stop()


def test_a_clean_photo_still_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "VISION_ANSWER_S", 20.0)
    app, srv = _wired(tmp_path, [{"content": "The total is 1075.00."}])
    assert _photo_turn(app) is True
    assert "1075.00" in _texts(app)[-1]
    srv.stop()


def test_a_text_turn_is_not_bounded(tmp_path, monkeypatch):
    """The bound belongs to the image call: a slow text model is not a
    failed photo."""
    monkeypatch.setattr(A, "VISION_ANSWER_S", 0.05)
    app, srv = _wired(tmp_path, [{"delay": 0.3, "content": "a slow answer"}])

    async def go():
        await app._route({"text": "how are you", "message_id": 1})
        return await wait_for_text(app, wait=20.0)

    assert run(go()) is True
    assert "a slow answer" in _texts(app)[-1]
    srv.stop()
