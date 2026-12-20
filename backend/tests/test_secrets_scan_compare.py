"""The scan's count means something only against main (12-20).

The fixtures carry fake keys on purpose, so every branch reports the same
findings as main. A Ready block that asks for "privacy scan clean" cannot be
met; the question it has to answer is whether *this branch* added a finding.
`--compare <ref>` answers that, and this pins both halves: an unchanged tree
reports the same count as main and exits 0, and a new key is named and exits 1.
"""
import os
import subprocess
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(BACKEND)
SCAN = os.path.join(BACKEND, "scripts", "secrets_scan.py")


def _run(*args):
    return subprocess.run([sys.executable, SCAN, *args], cwd=BACKEND,
                          capture_output=True, text=True, timeout=180)


def test_the_same_tree_reports_the_same_count_as_main_and_is_not_a_blocker():
    r = _run("--compare", "main")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "same as main" in r.stdout
    assert "none from this branch" in r.stdout


def test_a_new_key_is_named_as_new_and_blocks():
    # the scanner reads the working tree, so a file that is not committed is
    # enough to be a finding from this branch
    p = os.path.join(ROOT, "backend", "tests", "_scan_compare_probe.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write('KEY = "ghp_' + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8" + '"\n')
    # the scanner reads tracked files, so the probe has to be staged: an
    # untracked file is not part of the tree a publish would carry
    subprocess.run(["git", "-C", ROOT, "add", p], check=True)
    try:
        r = _run("--compare", "main")
    finally:
        subprocess.run(["git", "-C", ROOT, "rm", "-q", "--cached", p], check=False)
        os.remove(p)
    assert r.returncode == 1, r.stdout
    assert "NEW against main" in r.stdout
    assert "_scan_compare_probe.py" in r.stdout
