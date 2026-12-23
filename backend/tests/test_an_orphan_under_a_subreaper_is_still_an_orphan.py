"""The browser tests find a leftover browser by who adopted it. Under a
subreaper (a CI runner can have one) that is not pid 1, and a check for
ppid 1 alone never saw the leftover (main CI 12-23)."""
import os
import subprocess
import sys
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))

PROBE = textwrap.dedent("""
    import ctypes, os, sys
    sys.path.insert(0, sys.argv[1])
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.prctl(36, 1, 0, 0, 0) == 0      # PR_SET_CHILD_SUBREAPER
    import test_browser_forms as t
    print("ME", os.getpid(), "ADOPTERS", sorted(t.orphan_parents()))
""")


def test_the_subreaper_counts_as_an_orphans_parent():
    p = subprocess.run([sys.executable, "-c", PROBE, HERE],
                       capture_output=True, text=True, timeout=60,
                       cwd=os.path.dirname(HERE))
    assert "ADOPTERS" in p.stdout, (p.stdout, p.stderr[-600:])
    me = int(p.stdout.split("ME")[1].split()[0])
    adopters = p.stdout.split("ADOPTERS")[1]
    assert str(me) in adopters, p.stdout
