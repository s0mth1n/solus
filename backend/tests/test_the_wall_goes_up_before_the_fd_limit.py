"""A busy parent's child still holds every inherited fd while its preexec
runs, so the landlock wall has to go up before the fd limit is lowered: in the
other order the ruleset's own opens failed with "Too many open files" (main
CI, 4 of 22 runs)."""
import os
import resource

import pytest

from stick import landlock, shellrun


def test_the_wall_is_applied_before_the_limits(monkeypatch):
    order = []
    monkeypatch.setattr(landlock, "restrict",
                        lambda rules, deny_network=False: order.append("wall"))
    pre = shellrun._with_landlock(lambda: order.append("limits"), [])
    pre()
    assert order == ["wall", "limits"], order


@pytest.mark.skipif(landlock.abi() < 1, reason="no landlock here")
def test_a_parent_with_many_open_files_still_gets_its_wall(tmp_path):
    import subprocess
    import sys
    import textwrap
    code = textwrap.dedent("""
        import os, sys, resource, tempfile
        sys.path.insert(0, sys.argv[1])
        resource.setrlimit(resource.RLIMIT_NOFILE, (4096, 4096))
        keep = [open(os.devnull) for _ in range(1100)]   # a busy worker
        from stick import shellrun, landlock
        ws = tempfile.mkdtemp(); dd = tempfile.mkdtemp()
        out = open(os.path.join(ws, "o.txt"), "w+")
        rules = [landlock.rule(ws, "rw", "the workspace")]
        rules += [landlock.rule(p, "exec", "programs and libraries")
                  for p in ("/usr", "/bin", "/lib", "/lib64") if os.path.exists(p)]
        rules += [landlock.rule("/etc", "ro", "loader config")]
        rc, note = shellrun.run("echo inside", ws, 20, out, sandbox=False,
                                landlock_allow=rules, data_dir=dd)
        out.seek(0); print("RC", rc, out.read()[:300])
    """)
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    if hard != resource.RLIM_INFINITY and hard < 4096:
        pytest.skip("this box will not allow 4096 open files")
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.run([sys.executable, "-c", code, backend],
                       capture_output=True, text=True, timeout=60)
    assert "Too many open files" not in p.stdout, p.stdout
    assert "inside" in p.stdout, (p.stdout, p.stderr[-500:])
