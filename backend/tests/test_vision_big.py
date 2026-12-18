"""A phone's 108 megapixels is not an edge case, it is a phone.

Two refusals used to fire before the picture was ever shrunk, and both named a
limit the provider never stated:

- "larger than the model takes" for anything over 50 megapixels, when the
  model is never shown more than 1600 px of the picture;
- "the most I can send is 12 MB", when the provider's own measured ceiling is
  26,214,400 bytes and anything under it can be shrunk to fit.

The rule these tests pin: a refusal may only name a limit we measured on the
provider. Our own packaging numbers decide what we do, never what we tell him
the model can take.
"""

import io
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from PIL import Image  # noqa: E402

from test_core import FakeTG, make_cfg, wait_for_text  # noqa: E402

from solus import llm as llm_mod  # noqa: E402
from solus import vision  # noqa: E402
from solus.agent import Solus  # noqa: E402
from solus.config import Provider  # noqa: E402
from solus.llm import LLM  # noqa: E402
from solus.store import Store  # noqa: E402

# the one number in this file that came from the provider: a 400
# "payload below 26214400 bytes" at 36 MB, measured on nim-vision 12-16
PROVIDER_MAX = 26_214_400


def _jpeg(w, h, quality=85, noise=False):
    im = Image.new("RGB", (w, h), (238, 238, 238))
    if noise:
        import random
        random.seed(11)
        # THE NOISE IS BYTES, NOT A LIST OF TUPLES (12-19). A 4800x3600 frame
        # as a Python list is 17.28 million tuples - about two gigabytes live
        # before the encoder runs. Under load the process swaps and nothing can
        # interrupt it, because the allocation is inside PIL and CPython rather
        # than on a socket, so a per-test timeout never fires: two whole-tree
        # runs hung on this node for over 600 seconds while everything else had
        # already reported. The subject of these tests is the size cap, not the
        # noise, and frombytes gives the same random pixels without the list.
        im = Image.frombytes("RGB", (w, h), random.randbytes(w * h * 3))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def test_a_108_megapixel_photo_is_shrunk_and_sent():
    """12000x9000 is a phone's full-resolution frame. It used to be refused
    with a sentence about what the model takes."""
    data = _jpeg(12000, 9000)
    out = vision.read(data)
    assert out.get("shrunk") is True, out.get("shrunk")
    assert max(out["width"], out["height"]) <= vision.MAX_SIDE, out["width"]
    assert len(out["b64"]) > 0


def test_a_photo_above_our_old_cap_is_sent_because_the_provider_takes_it():
    """Between 12 MB and the provider's ceiling: refused before, sent now."""
    data = _jpeg(4800, 3600, quality=95, noise=True)
    assert len(data) > 12 * 1024 * 1024, len(data)
    assert len(data) < PROVIDER_MAX, len(data)
    out = vision.read(data)
    assert max(out["width"], out["height"]) <= vision.MAX_SIDE
    assert out.get("shrunk") is True


def test_a_photo_over_the_old_ceiling_is_shrunk_rather_than_refused():
    """There is no byte refusal any more (12-17): the 26,214,400 figure came
    from one response, could not be reproduced, and a sentence may only name
    a number we can stand behind. _shrink brings a 32 MB picture under a
    megabyte, so the gate was never doing the work."""
    data = _jpeg(4800, 3600, quality=100, noise=True)
    assert len(data) > PROVIDER_MAX, len(data)
    out = vision.read(data)
    assert out.get("shrunk") is True
    assert out["size"] <= vision.MAX_SEND_BYTES, out["size"]


def test_no_refusal_blames_the_model_for_our_own_pixel_ceiling():
    """The sentence is the defect: it wore the provider's authority for a
    number we invented."""
    import inspect
    src = inspect.getsource(vision)
    assert "larger than the model takes" not in src, (
        "the pixel refusal still names the model for our own ceiling")


class _DroppingServer:
    """A provider that closes the connection when the body is over a limit.

    Measured against the hosted API on 12-17: a 25.3 MB body produced a
    ReadError with no status at all, not a 4xx we could read. This is that
    shape, at a size a test can afford."""

    def __init__(self, limit: int):
        self.limit = int(limit)
        self.sizes = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0) or 0)
                outer.sizes.append(n)
                if n > outer.limit:
                    try:
                        self.connection.close()
                    except Exception:                      # noqa: BLE001
                        pass
                    self.close_connection = True
                    return
                body = json.dumps({"choices": [{
                    "message": {"role": "assistant", "content": "seen"},
                    "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self):
        try:
            self.httpd.shutdown()
        except Exception:                                  # noqa: BLE001
            pass


def _app_on(srv_url, tmp_path):
    os.environ["K1"] = "test"
    prov = Provider(name="p1", base_url=srv_url, api_key_env="K1",
                    model="m1", vision=True, timeout=10)
    cfg = make_cfg(tmp_path, [prov])
    cfg.require_search = False
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    for p in app.cfg.providers:
        p.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()
    return app


def _photo_turn(app, data):
    import asyncio

    async def file_bytes(fid):
        return data

    app.tg.file_bytes = file_bytes

    async def go():
        await app._route({"photo_file_id": "p1", "text": "what is this?",
                          "message_id": 1})
        return await wait_for_text(app, wait=25.0)

    got = asyncio.run(go())
    texts = [t for k, t in app.tg.sent if k == "text"]
    return got, (texts[-1] if texts else "")


def test_a_dropped_connection_on_a_big_picture_names_the_picture(
        tmp_path, monkeypatch):
    """The failure the row is about: above the practical limit the provider
    drops the connection and there is no status to read, so the old path said
    "the image reader failed on it" - a size rejection wearing the model's
    name."""
    monkeypatch.setattr(llm_mod, "VISION_DROP_BYTES", 100_000)
    srv = _DroppingServer(limit=50_000)
    try:
        app = _app_on(srv.url, tmp_path)
        data = _jpeg(900, 700, quality=95, noise=True)
        got, reply = _photo_turn(app, data)
        assert got, "no reply"
        assert srv.sizes, "nothing was even sent"
        assert "couldn't send that picture" in reply, reply
        assert "MB" in reply, reply
        assert "reader failed" not in reply, reply
    finally:
        srv.stop()


def test_a_dropped_connection_on_a_small_picture_is_still_a_failure(
        tmp_path, monkeypatch):
    """The control, so the sentence cannot become a way of blaming the picture
    for every network drop: under the threshold a drop stays a plain failure."""
    monkeypatch.setattr(llm_mod, "VISION_DROP_BYTES", 24 * 1024 * 1024)
    srv = _DroppingServer(limit=50_000)
    try:
        app = _app_on(srv.url, tmp_path)
        data = _jpeg(900, 700, quality=95, noise=True)
        got, reply = _photo_turn(app, data)
        assert got, "no reply"
        assert "reader failed" in reply, reply
        assert "couldn't send that picture" not in reply, reply
    finally:
        srv.stop()
