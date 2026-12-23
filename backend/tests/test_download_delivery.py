"""A download he asked for comes back to him.

The row: Chromium writes into data_dir/downloads, which is 0700 and owned by
the daemon, browser_downloads lists only name and size, and the delivery path
refuses anything outside the workspace ("it sits outside the folder I work
in"). So the file exists, he cannot get it, and nothing in the product can
give it to him.

What is asserted here is what he receives: the file is in his folder, marked
for delivery, with the bytes it had. The mode of the download folder is not
the subject and does not change.
"""
import asyncio
import os

from stick import shellrun, tools
from test_egress import _ctx


def _downloads(ctx):
    d = os.path.join(str(ctx.cfg.data_dir), "downloads")
    os.makedirs(d, exist_ok=True)
    return d


def _tool(name, args, ctx):
    return asyncio.run(tools.run_tool(name, args, ctx))


def test_a_download_can_be_handed_to_him(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    ctx = _ctx(tmp_path)
    d = _downloads(ctx)
    payload = b"%PDF-1.4 the report\n"
    with open(os.path.join(d, "report.pdf"), "wb") as f:
        f.write(payload)

    out = _tool("send_download", {"name": "report.pdf"}, ctx)

    assert "report.pdf" in out
    marked = [p for p in ctx.files if os.path.basename(p) == "report.pdf"]
    assert marked, ctx.files
    landed = marked[0]
    assert landed.startswith(shellrun.workspace_root()), landed
    with open(landed, "rb") as f:
        assert f.read() == payload
    assert os.path.exists(os.path.join(d, "report.pdf"))
    # and it is a file the rest of the product can read: group-readable,
    # never world-readable, the same posture as a shell artifact
    mode = os.stat(landed).st_mode & 0o777
    assert mode == 0o660, oct(mode)
    # the tool has to be in the schema the model is given, or the flow is
    # unreachable however well it works
    assert "send_download" in tools._grouped(), "in no toolset: unreachable"
    assert "send_download" in tools.UNGROUPED_OK
    assert "send_download" in tools.READ_ONLY_OFF, "it copies and sends"


def test_a_partial_download_is_not_handed_over(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    ctx = _ctx(tmp_path)
    d = _downloads(ctx)
    with open(os.path.join(d, "big.zip.crdownload"), "wb") as f:
        f.write(b"half")
    out = _tool("send_download", {"name": "big.zip.crdownload"}, ctx)
    assert "still" in out.lower()
    assert not ctx.files


def test_a_name_that_is_not_a_download_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    ctx = _ctx(tmp_path)
    d = _downloads(ctx)
    # A REAL FILE WITH THE TRAVERSAL'S BASENAME. Without it this test passed
    # for the empty-folder reason: the name was reduced to "passwd", nothing
    # matched, and the refusal looked like a path check that was not there.
    with open(os.path.join(d, "passwd"), "wb") as f:
        f.write(b"not the shadow file")
    for name in ("../../etc/passwd", "sub/passwd", "..", "", "nothing.zip"):
        out = _tool("send_download", {"name": name}, ctx)
        assert "error" in out.lower(), (name, out)
    assert not ctx.files, ctx.files
    # and the honest name still works, so the refusal is the path and not the
    # file
    ok = _tool("send_download", {"name": "passwd"}, ctx)
    assert "passwd" in ok and len(ctx.files) == 1, ok

def test_a_link_out_of_the_downloads_folder_is_refused(tmp_path, monkeypatch):
    """A name with no separator can still name a different file: a symlink
    planted in the downloads folder delivers its target's bytes. The folder
    being 0700 and daemon-owned is the same argument as "the name has no
    separator", and it fails the same way the day the assumption changes, so
    the containment is checked rather than assumed."""
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    ctx = _ctx(tmp_path)
    d = _downloads(ctx)
    secret = tmp_path / "outside.txt"
    secret.write_bytes(b"not for him")
    os.symlink(str(secret), os.path.join(d, "innocent.pdf"))

    out = _tool("send_download", {"name": "innocent.pdf"}, ctx)

    assert "error" in out.lower(), out
    assert "outside" in out.lower(), out
    assert not ctx.files, ctx.files
    with open(os.path.join(d, "real.pdf"), "wb") as f:
        f.write(b"%PDF-1.4 real\n")
    ok = _tool("send_download", {"name": "real.pdf"}, ctx)
    assert "real.pdf" in ok and len(ctx.files) == 1, ok
