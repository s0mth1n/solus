"""One atomic-write path for files on disk.

A blob at its final path is always complete: temp beside the file, fsync,
rename. Without it a write that dies part way leaves a truncated file, and
every later reader - and every sentence the product says about that file -
is built on bytes that are wrong.

This lives here rather than in the callers because the tree grew the same
sequence twice (checkpoints.py for its blobs, agent.py for an edit to a
delivered file) and a second copy is how the two drift.
"""
import os
import secrets


def atomic_write_bytes(path: str, body: bytes) -> None:
    """Write whole or not at all."""
    # UNIQUE PER WRITE (main 12-17): a fixed suffix collided when the same
    # target was written twice at once - one write's temp deleted by the
    # other's cleanup. pid plus a short random keeps the name in the same
    # directory (so the rename stays atomic) and out of everyone else's way.
    tmp = "%s.%d.%s.tmp" % (path, os.getpid(), secrets.token_hex(4))
    try:
        with open(tmp, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: str, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding))
