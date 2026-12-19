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


# --- where it lands ---------------------------------------------------------
#
# The tests above hand `shots_dir` over themselves, which is exactly how the
# wiring bug survived: the line that decides where the real tool writes is in
# register(), and nothing exercised it. These go through register().

class FakeCfg:
    def __init__(self, data_dir):
        self.data_dir = str(data_dir)


class FakeAgent:
    """The parts of the agent that register() and the tool touch."""

    def __init__(self, data_dir):
        self.cfg = FakeCfg(data_dir)
        self.approve = None
        self.phone = None


def registered(app, port):
    """A PhoneTools built the way the agent builds it, on the fake socket."""
    import os as _os
    from solus import phone as phonemod
    old = _os.environ.get("SOLUS_APP_PORT")
    _os.environ["SOLUS_APP_PORT"] = str(port)
    try:
        return phonemod.register(app)
    finally:
        if old is None:
            _os.environ.pop("SOLUS_APP_PORT", None)
        else:
            _os.environ["SOLUS_APP_PORT"] = old


def shot_through_register(tmp_path, result, where=""):
    async def main():
        app_sock = FakeApp(result)
        port = await app_sock.start()
        agent = FakeAgent(tmp_path)
        pt = registered(agent, port)
        try:
            return await pt.call("phone_screenshot", {}, where=where), pt
        finally:
            app_sock.srv.close()
    return run(main())


def test_register_wires_the_base_out_dir(tmp_path):
    # the line that was wrong: a turn with no task of its own falls back here
    _, pt = shot_through_register(tmp_path, {"png": base64.b64encode(png()).decode()})
    assert pt.shots_dir == os.path.join(str(tmp_path), "out"), pt.shots_dir


def test_a_tasks_screenshot_lands_in_that_tasks_own_dir(tmp_path):
    where = os.path.join(str(tmp_path), "out", "w12")
    out, _ = shot_through_register(
        tmp_path, {"png": base64.b64encode(png()).decode()}, where)
    path = out[len("screenshot: "):]
    assert os.path.dirname(path) == where, path
    # and not at the top of out/, where the next task's files live
    assert os.path.dirname(path) != os.path.join(str(tmp_path), "out"), path


def test_two_tasks_never_write_beside_each_other(tmp_path):
    data = base64.b64encode(png()).decode()
    a, _ = shot_through_register(tmp_path, {"png": data},
                                 os.path.join(str(tmp_path), "out", "w12"))
    b, _ = shot_through_register(tmp_path, {"png": data},
                                 os.path.join(str(tmp_path), "out", "w13"))
    pa, pb = a[len("screenshot: "):], b[len("screenshot: "):]
    assert os.path.dirname(pa) != os.path.dirname(pb), (pa, pb)
    assert os.path.isfile(pa) and os.path.isfile(pb)
    top = os.path.join(str(tmp_path), "out")
    assert [n for n in os.listdir(top) if n.endswith(".png")] == [], os.listdir(top)


def test_a_turn_with_no_task_lands_in_the_base_out_dir(tmp_path):
    out, _ = shot_through_register(tmp_path, {"png": base64.b64encode(png()).decode()})
    path = out[len("screenshot: "):]
    assert os.path.dirname(path) == os.path.join(str(tmp_path), "out"), path


def _private_fallback(tmp_path, monkeypatch):
    """Point the temp dir at tmp_path and forget any dir this process made,
    so the fallback is created fresh where the test can see it."""
    import tempfile
    from solus import phone
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(phone, "_PRIVATE_SHOTS", None)


def test_an_unwritable_dir_at_the_old_shared_name_does_not_break_it(
        tmp_path, monkeypatch):
    # what a root run (or another user) leaves behind: the old fixed name,
    # owned by someone else. It used to raise PermissionError here.
    _private_fallback(tmp_path, monkeypatch)
    old = tmp_path / "solus-phone-shots"
    old.mkdir()
    old.chmod(0o500)
    try:
        out = shot({"png": base64.b64encode(png()).decode()})
    finally:
        old.chmod(0o700)
    assert out.startswith("screenshot: "), out
    path = out[len("screenshot: "):]
    assert os.path.isfile(path), path
    assert os.path.dirname(path) != str(old), path
    assert list(old.iterdir()) == []


def test_a_symlink_planted_at_the_old_name_does_not_get_the_pixels(
        tmp_path, monkeypatch):
    _private_fallback(tmp_path, monkeypatch)
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    (tmp_path / "solus-phone-shots").symlink_to(theirs)
    out = shot({"png": base64.b64encode(png()).decode()})
    assert out.startswith("screenshot: "), out
    assert list(theirs.iterdir()) == [], "a planted link got his screen"


def test_the_fallback_dir_is_this_processs_own_and_private(
        tmp_path, monkeypatch):
    _private_fallback(tmp_path, monkeypatch)
    a = shot({"png": base64.b64encode(png()).decode()})
    b = shot({"png": base64.b64encode(png()).decode()})
    d = os.path.dirname(a[len("screenshot: "):])
    assert d == os.path.dirname(b[len("screenshot: "):]), (a, b)
    st = os.stat(d)
    assert st.st_mode & 0o777 == 0o700, oct(st.st_mode)
    assert st.st_uid == os.getuid()
    assert os.path.basename(d) != "solus-phone-shots", d
