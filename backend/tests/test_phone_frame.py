"""A frame request returns either the frame's facts or the line that says why not.

The reason a frame cannot be read is a state only the phone knows - never
asked, prompt waiting, refused, session ended - so the app sends the sentence
and this passes it on unchanged. Nothing here keeps a copy: the result names
the frame's size and says it was dropped, and the pixels never appear in it.
"""

import asyncio
import base64
import json
import struct
import zlib

from solus.phone import PhoneTools


def run(c):
    return asyncio.run(c)


def _chunk(kind, data):
    body = kind + data
    return (struct.pack(">I", len(data)) + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))


def png(w=16, h=16):
    """A real PNG, built with the standard library so the test needs nothing."""
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw))
            + _chunk(b"IEND", b""))


class FakeApp:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.srv = None

    async def _h(self, rd, wr):
        req = json.loads(await rd.readline())
        self.calls.append(req["method"])
        out = {"id": req["id"], "ok": True, "result": self.result}
        wr.write((json.dumps(out) + "\n").encode())
        await wr.drain()
        wr.close()

    async def start(self):
        self.srv = await asyncio.start_server(self._h, "127.0.0.1", 0)
        return self.srv.sockets[0].getsockname()[1]


def frame(result):
    async def main():
        app = FakeApp(result)
        port = await app.start()
        pt = PhoneTools(token_file="", port=port)
        try:
            return await pt.call("phone_frame"), app
        finally:
            app.srv.close()
    return run(main())


def test_a_frame_comes_back_as_its_size_and_is_not_kept():
    out, app = frame({"png": base64.b64encode(png()).decode(),
                      "width": 16, "height": 16})
    assert "frame" in app.calls, app.calls
    assert "16x16" in out, out
    assert "read once and dropped" in out, out
    # no copy of the pixels travels back to the model
    assert base64.b64encode(png()).decode() not in out
    assert len(out) < 300, out


def test_the_refusal_line_is_passed_on_as_the_phone_wrote_it():
    line = ("he said no to screen capture on the phone, so the screen stays "
            "unreadable until he allows it in Solus.")
    out, _ = frame({"refusal": line})
    assert out == line, out
    # a state, not a fault: the line already says what fixes it
    assert not out.startswith("error:"), out


def test_an_empty_frame_is_an_error_rather_than_a_blank_success():
    out, _ = frame({"width": 16, "height": 16})
    assert out.startswith("error:"), out


def test_something_that_is_not_a_picture_says_so():
    out, _ = frame({"png": base64.b64encode(b"not a png at all").decode()})
    assert out.startswith("error:"), out
    # the specific failure: the bytes decoded, and were not an image
    assert "readable image" in out, out
    assert "not valid base64" not in out, out


def test_bad_base64_is_an_error_not_a_crash():
    out, _ = frame({"png": "!!!! not base64 !!!!"})
    assert out.startswith("error:"), out
    # and it says which failure: an error raised for the wrong reason would
    # pass an assertion that only checks for "error:"
    assert "not valid base64" in out, out
    assert "readable image" not in out, out
