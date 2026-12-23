"""The worker is family, not a second writer (main 12-19).

stick/workerd.py is the subprocess the agent spawns for every background task,
and it opens its own Store. With the directory claim in place, a child that
took a second claim would be refused - every job failing at start, and the
process most likely to be writing while the agent writes is exactly the one
that would be locked out. The parent hands its descriptor over instead:
pass_fds plus two env vars, and the child adopts it.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import dirlock
from stick.store import Store

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD = """\
import sys
sys.path.insert(0, %r)
from stick.store import Store
st = Store(%r)
st.remember('fact', 'written by the worker')
print('WORKER OK', bool(st.recall('worker')))
st.close()
"""


def test_a_worker_that_inherits_the_claim_is_not_refused(tmp_path):
    data = str(tmp_path)
    holder = Store(data)
    try:
        fd = dirlock.fd_for(data)
        assert fd is not None, "the holder has no descriptor to hand over"
        out = subprocess.run(
            [sys.executable, "-c", CHILD % (_HERE, data)],
            capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PYTHONPATH=_HERE,
                     **{dirlock.ENV_FD: str(fd), dirlock.ENV_DIR: data}),
            pass_fds=(fd,))
        text = out.stdout + out.stderr
        assert "WORKER OK True" in text, text
        # the parent's claim survived the child closing its copy
        assert dirlock.state(data) == "held"
        holder.remember("fact", "the parent still writes")
        assert holder.recall("still writes")
    finally:
        holder.close()


def test_a_child_without_the_inherited_claim_is_still_refused(tmp_path):
    data = str(tmp_path)
    holder = Store(data)
    try:
        out = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r)\n" % _HERE
             + "from stick.store import Store\n"
             + "Store(%r)\n" % data
             + "print('OPENED')\n"],
            capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PYTHONPATH=_HERE))
        assert "OPENED" not in out.stdout, out.stdout
        assert "already holds" in (out.stdout + out.stderr)
    finally:
        holder.close()


def test_an_inherited_claim_is_never_unlocked_by_the_child(tmp_path):
    """flock belongs to the open file description: an adopted claim that
    unlocked on release would release the parent's claim too. Measured in a
    real child process, because that is where adoption happens."""
    data = str(tmp_path)
    holder = Store(data)
    try:
        fd = dirlock.fd_for(data)
        code = ("import sys\n"
                "sys.path.insert(0, %r)\n"
                "from stick import dirlock\n"
                "tok = dirlock.claim(%r, exclusive=True)\n"
                "print('ADOPTED', tok.get('inherited'), tok.get('fd') == %d)\n"
                "dirlock.release(tok)\n"
                "print('RELEASED')\n") % (_HERE, data, fd)
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PYTHONPATH=_HERE,
                     **{dirlock.ENV_FD: str(fd), dirlock.ENV_DIR: data}),
            pass_fds=(fd,))
        text = out.stdout + out.stderr
        assert "ADOPTED True True" in text, text
        assert dirlock.state(data) == "held", (
            "the child's release dropped the family's claim")
        holder.remember("fact", "still writing after the child released")
        assert holder.recall("still writing")
    finally:
        holder.close()
