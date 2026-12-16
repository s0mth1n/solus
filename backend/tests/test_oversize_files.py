"""A file the channel will not take as one message.

Telegram takes 50MB from a bot and WhatsApp far less, and his files are often
bigger. The boundary is what matters here: exactly at the cap, one byte over,
and a size that is not known until the file stops growing. A file over the cap
used to end with "say the word and I'll make a smaller version", so the file
he asked for arrived nowhere; it now names its size and the cap and comes in
parts the channel does take, with the join line.
"""

import os

from test_core import make_app, run

LIMIT = 50 * 1024 * 1024


def sparse(path, size):
    """A file of `size` bytes without writing them."""
    with open(path, "wb") as f:
        f.truncate(size)
    return path


def said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def docs(app):
    return [b for k, b in app.tg.sent if k == "doc"]


def deliver(app, path):
    return run(app._deliver_files([str(path)], reply_to=1, title=""))


def test_a_file_exactly_at_the_cap_goes_as_one_file(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    path = sparse(os.path.join(out, "exactly-50.pdf"), LIMIT)
    try:
        sent = deliver(app, path)
    finally:
        srv.stop()
    assert sent == [str(path)], sent
    assert docs(app) == [str(path)], app.tg.sent
    assert not any("parts" in t for t in said(app)), said(app)


def test_one_byte_over_the_cap_names_the_size_and_the_cap(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    path = sparse(os.path.join(out, "big-build.apk"), LIMIT + 1)
    try:
        deliver(app, path)
        lines = said(app)
    finally:
        srv.stop()
    assert lines, "he was told nothing"
    assert "50MB" in lines[0] and "up to 50MB" in lines[0], lines[0]
    assert "big-build.apk" in lines[0], lines[0]


def test_a_file_over_the_cap_arrives_in_parts_that_fit(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    size = LIMIT + 8 * 1024 * 1024            # 58MB: two parts
    path = sparse(os.path.join(out, "bundle.zip"), size)
    try:
        deliver(app, path)
        lines = said(app)
        parts = [p for p in docs(app) if ".part" in p]
        names = getattr(app.tg, "doc_names", [])
        sizes = [os.path.getsize(p) for p in parts]
    finally:
        srv.stop()
    assert len(parts) == 2, (parts, lines)
    assert all(s <= LIMIT for s in sizes), sizes
    assert sum(sizes) == size, (sizes, size)
    assert all(".part1of2" in p or ".part2of2" in p for p in parts), parts
    assert any("in 2 parts" in t and "cat " in t for t in lines), lines
    assert "bundle.zip" in names[0] or "bundle.zip.part" in str(names), names


def test_a_file_too_big_to_split_usefully_says_so(tmp_path):
    """More than eight parts is not a delivery: it is named, not shredded."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    path = sparse(os.path.join(out, "huge.mov"), 9 * LIMIT)
    try:
        deliver(app, path)
        lines = said(app)
        parts = [p for p in docs(app) if ".part" in p]
    finally:
        srv.stop()
    assert parts == [], parts
    assert any("more than 8 parts" in t for t in lines), lines
    assert any("Files" in t for t in lines), lines


def test_a_size_that_is_not_known_yet_is_said_as_that(tmp_path):
    """A file still being written has no size to compare: it says so instead
    of guessing, and nothing goes out."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    path = sparse(os.path.join(out, "growing.mp4"), 1024)

    async def unknown(p):
        return None
    app._final_size = unknown
    try:
        deliver(app, path)
        lines = said(app)
    finally:
        srv.stop()
    assert lines and "still downloading" in lines[0], lines
    assert docs(app) == [], app.tg.sent


def test_the_cap_is_asked_of_the_channel_not_assumed(tmp_path):
    """A channel that declares a smaller cap is believed, and the line says
    that number."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.tg.file_limit = 16 * 1024 * 1024
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    path = sparse(os.path.join(out, "clip.mp4"), 20 * 1024 * 1024)
    try:
        deliver(app, path)
        lines = said(app)
        parts = [p for p in docs(app) if ".part" in p]
    finally:
        srv.stop()
    assert "up to 16MB" in lines[0], lines[0]
    assert len(parts) == 2, (parts, lines)


def test_a_file_that_fits_is_not_split_even_when_asked_directly(tmp_path):
    """The call site guards this, and the helper has to hold it too: a part
    is a little under the cap, so exactly-at-cap comes back as two parts from
    here, and the next caller would ship a file that never needed splitting."""
    cap = 4096
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    split_dir = os.path.join(out, "split")
    try:
        at_cap = sparse(os.path.join(out, "at-cap.bin"), cap)
        assert run(app._split_for_channel(at_cap, "at-cap.bin", cap)) == []
        assert not os.path.isdir(split_dir), os.listdir(split_dir)
        under = sparse(os.path.join(out, "under.bin"), cap - 1)
        assert run(app._split_for_channel(under, "under.bin", cap)) == []
        assert not os.path.isdir(split_dir), os.listdir(split_dir)
        over = sparse(os.path.join(out, "over.bin"), cap + 1)
        parts = run(app._split_for_channel(over, "over.bin", cap))
    finally:
        srv.stop()
    assert len(parts) == 2, parts
    assert all(os.path.getsize(p) <= cap for p, _ in parts), parts
