"""A file the agent writes for him is his alone.

The data folder was made private once, which fixed the files that existed. The
next file - an attachment, a split part, an export, a memory file - landed with
the process umask, so the same problem came back one file at a time. These
tests write through the paths that produce a file and read the mode back.
"""
import os
import stat
import sys

from solus import memfiles, privatefs
from test_core import make_app, run


def mode_of(path):
    return stat.S_IMODE(os.stat(str(path)).st_mode)


def test_an_inbound_attachment_is_private(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = app._save_inbound("note.txt", b"hello")
        got = mode_of(path)
    finally:
        srv.stop()
    assert got & 0o077 == 0, oct(got)


def test_a_split_part_of_a_delivery_is_private(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        out = os.path.join(str(app.cfg.data_dir), "out")
        os.makedirs(out, exist_ok=True)
        src = os.path.join(out, "big.bin")
        with open(src, "wb") as f:
            f.write(b"x" * 9000)
        parts = run(app._split_for_channel(src, "big.bin", 4096))
        assert parts, "the file was not split, so there is nothing to check"
        got = [mode_of(p) for p, _n in parts]
    finally:
        srv.stop()
    assert all(m & 0o077 == 0 for m in got), [oct(m) for m in got]


def test_a_memory_file_is_private(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        memfiles.write(str(app.cfg.data_dir), "user", "a fact about him")
        got = mode_of(memfiles.path_of(str(app.cfg.data_dir), "user"))
    finally:
        srv.stop()
    assert got & 0o077 == 0, oct(got)


def test_a_document_the_agent_builds_is_private(tmp_path):
    from solus import docgen
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        out = os.path.join(str(app.cfg.data_dir), "out", "report.pdf")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        docgen.build_pdf("Report", "The freight total is 1000 rupees.",
                         out, data_dir=str(app.cfg.data_dir))
        got = mode_of(out)
    finally:
        srv.stop()
    assert got & 0o077 == 0, oct(got)


def test_private_open_creates_a_private_file_even_with_a_loose_umask(tmp_path):
    """The explicit way in, for a write site that cannot rely on the umask."""
    old = os.umask(0o022)
    try:
        path = os.path.join(str(tmp_path), "scratch.txt")
        with privatefs.private_open(path, "w") as f:
            f.write("x")
        got = mode_of(path)
    finally:
        os.umask(old)
    assert got == 0o600, oct(got)


def test_a_private_file_still_reaches_him(tmp_path):
    """Privacy must not cost delivery: the file a send path picks up has to
    be readable by it and arrive. A 0600 file that nothing can send would be
    the worst trade available."""
    from solus import docgen
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        out = os.path.join(str(app.cfg.data_dir), "out", "report.pdf")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        docgen.build_pdf("Report", "The freight total is 1000 rupees.",
                         out, data_dir=str(app.cfg.data_dir))
        sent = run(app._deliver_files([out], reply_to=1, title=""))
        docs = [p for k, p in app.tg.sent if k == "doc"]
        body = open(out, "rb").read()          # what the send path reads
    finally:
        srv.stop()
    assert mode_of(out) & 0o077 == 0, oct(mode_of(out))
    assert docs == [out], app.tg.sent
    assert sent == [out], sent
    assert body[:4] == b"%PDF" and len(body) > 500, len(body)


def test_a_folder_the_agent_makes_is_private_too(tmp_path):
    """A 0600 file in a world-readable folder still leaks its name, its size
    and its existence."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        inbox = os.path.dirname(app._save_inbound("note.txt", b"hi"))
        src = os.path.join(str(app.cfg.data_dir), "out", "big.bin")
        os.makedirs(os.path.dirname(src), exist_ok=True)
        with open(src, "wb") as f:
            f.write(b"x" * 9000)
        parts = run(app._split_for_channel(src, "big.bin", 4096))
        split = os.path.dirname(parts[0][0]) if parts else ""
        got = (mode_of(inbox), mode_of(split))
    finally:
        srv.stop()
    assert got[0] == 0o700, oct(got[0])
    assert got[1] == 0o700, oct(got[1])


def test_a_file_in_a_folder_the_agent_did_not_make_is_still_private(tmp_path):
    """The file is his even where the folder is not: the mode still holds,
    and the folder's own mode is left alone because it is not the agent's."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o755)
    try:
        out = shared / "export.txt"
        with open(out, "w") as f:
            f.write("x")
        got = (mode_of(out), mode_of(shared))
    finally:
        srv.stop()
    assert got[0] & 0o077 == 0, oct(got[0])
    assert got[1] == 0o755, oct(got[1])
