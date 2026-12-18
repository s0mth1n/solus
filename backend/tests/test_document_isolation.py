"""The document child's network isolation, where unshare is not permitted.

The threat model used to admit: where `unshare -n` is refused, the isolation
in force is the socket block, which stops the reader's own sockets and not a C
library's. The child now gets a real network namespace from the box the shell
tools already go through, and `isolation()` names which of the three it got
rather than claiming one it did not.
"""
import os
import shlex
import socket
import subprocess
import sys
import threading
import zipfile

import pytest

from solus import sandbox, untrusted


def _doc(tmp_path):
    p = tmp_path / "doc.docx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml",
                   "<w:document><w:body><w:p><w:t>Quarterly report</w:t>"
                   "</w:p></w:body></w:document>")
    return str(p)


def test_the_isolation_it_names_is_one_it_actually_got():
    iso = untrusted.isolation()
    assert iso in ("network namespace (unshare -n)",
                   "network namespace (bwrap --unshare-net)",
                   "sockets blocked in the child (no network namespace "
                   "available)")
    # and the name matches what the box can do right now
    if iso.startswith("network namespace (bwrap"):
        assert sandbox.resolve_launcher()


def test_the_child_in_the_box_cannot_reach_a_local_port(tmp_path):
    if not untrusted.isolation().startswith("network namespace (bwrap"):
        pytest.skip("this box gets a namespace from unshare, or none at all")
    # a listener on loopback, outside the box
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        script = ("import socket, sys\n"
                  f"s = socket.socket()\n"
                  f"s.settimeout(2)\n"
                  f"try:\n"
                  f"    s.connect(('127.0.0.1', {port}))\n"
                  "    print('REACHED')\n"
                  "except OSError as e:\n"
                  "    print('refused', type(e).__name__)\n")
        argv = sandbox.build_argv(
            "exec " + shlex.join([sys.executable, "-c", script]),
            str(ws), str(ws), launcher=sandbox.resolve_launcher(), net=False)
        out = subprocess.run(argv, capture_output=True, text=True,
                             timeout=20).stdout
        assert "REACHED" not in out, out
        assert "refused" in out, out
    finally:
        srv.close()


def test_a_real_document_still_reads_through_the_box(tmp_path):
    text, why = untrusted.extract(_doc(tmp_path))
    assert why == "", why
    assert "Quarterly report" in text
