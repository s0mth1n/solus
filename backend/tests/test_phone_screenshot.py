"""A screenshot comes back as a path to a real image, never as pixels.

The tool says it returns a file path, and it used to return the app's base64
cut to 500 characters: a fragment of an image that the model cannot read and
cannot tell is a fragment. These tests hold the shape of the answer: a path to
a file that exists and is a real picture, and no pixels in the reply at all,
however large the picture is.
"""

import asyncio
import base64
import json
import os
import random
import struct
import zlib

from solus import vision
from solus.phone import PhoneTools


def run(c):
    return asyncio.run(c)


def _chunk(kind, data):
    body = kind + data
    return (struct.pack(">I", len(data)) + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))


def png(w=16, h=16, noise=False):
    """A real PNG, built with the standard library."""
    rnd = random.Random(7)          # random pixels: they do not compress away
    row = (lambda y: bytes(rnd.randrange(256) for _ in range(w * 3)))
    raw = b"".join(b"\x00" + (row(y) if noise else b"\x00\x00\x00" * w)
                   for y in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw, 6))
            + _chunk(b"IEND", b""))


class FakeApp:
    def __init__(self, result):
        self.result = result
        self.srv = None

    async def _h(self, rd, wr):
        req = json.loads(await rd.readline())
        out = {"id": req["id"], "ok": True, "result": self.result}
        wr.write((json.dumps(out) + "\n").encode())
        await wr.drain()
        wr.close()

    async def start(self):
        self.srv = await asyncio.start_server(self._h, "127.0.0.1", 0)
        return self.srv.sockets[0].getsockname()[1]


def shot(result, shots_dir=""):
    async def main():
        app = FakeApp(result)
        port = await app.start()
        pt = PhoneTools(token_file="", port=port, shots_dir=shots_dir)
        try:
            return await pt.call("phone_screenshot")
        finally:
            app.srv.close()
    return run(main())


def test_the_reply_is_a_path_to_a_file_that_is_a_real_image(tmp_path):
    data = png()
    out = shot({"png": base64.b64encode(data).decode()}, str(tmp_path))
    assert out.startswith("screenshot: "), out
    path = out[len("screenshot: "):]
    assert os.path.isfile(path), path
    assert os.path.dirname(path) == str(tmp_path), path
    with open(path, "rb") as f:
        written = f.read()
    assert written == data, "the file is not the bytes the phone sent"
    img = vision.read(written)                 # it parses as a picture
    assert (img["width"], img["height"]) == (16, 16), img
    # nothing is left half-written next to it
    assert [p for p in os.listdir(tmp_path) if p.endswith(".part")] == []


def test_no_pixels_are_in_the_reply():
    data = png()
    out = shot({"png": base64.b64encode(data).decode()})
    assert base64.b64encode(data).decode()[:40] not in out, out
    assert "iVBOR" not in out, out
    assert len(out) < 300, out


def test_a_picture_too_big_to_print_still_answers_with_a_path(tmp_path):
    # the old reply was the payload cut to 500 characters; a large picture is
    # exactly the case that produced a fragment, so it must not grow the reply
    data = png(240, 240, noise=True)
    assert len(base64.b64encode(data)) > 5000, "the fixture is too small to prove anything"
    out = shot({"png": base64.b64encode(data).decode()}, str(tmp_path))
    assert out.startswith("screenshot: "), out
    assert len(out) < 300, out
    assert os.path.isfile(out[len("screenshot: "):])


def test_a_failed_screenshot_is_an_error_with_the_reason():
    out = shot({"success": False, "error": "no screen access"})
    assert out.startswith("error:"), out
    assert "no screen access" in out, out


def test_a_missing_screenshot_is_an_error_not_an_empty_path():
    assert shot({}).startswith("error:")
    assert shot("").startswith("error:")


def test_something_that_is_not_an_image_says_so_and_writes_nothing(tmp_path):
    out = shot({"png": base64.b64encode(b"not an image").decode()}, str(tmp_path))
    assert out.startswith("error:"), out
    assert "readable image" in out, out
    assert os.listdir(tmp_path) == [], os.listdir(tmp_path)
