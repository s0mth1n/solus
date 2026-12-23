"""VISION rule 67, "never in code": a key-shaped credential pasted into the
code, the scripts, the deploy files or the docs reds the suite before it can
ship. The scan never prints the value it found."""
import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "scripts", "key_scan.py")
spec = importlib.util.spec_from_file_location("key_scan", SCRIPT)
key_scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(key_scan)


def _fake_key():
    # built from pieces at run time, so this file never holds the shape
    return "gh" + "p_" + "Q7" * 15


def test_the_tree_carries_no_key_literal():
    bad = key_scan.unallowed(key_scan.scan())
    assert not bad, [f"{p}:{n} ({k})" for p, n, k in bad]


def test_a_planted_key_is_found(tmp_path):
    f = tmp_path / "module.py"
    f.write_text("TOKEN = '" + _fake_key() + "'\n")
    hits = key_scan.scan([str(f)])
    assert hits == [(str(f), 1, "ghp")], hits


def test_the_scan_never_prints_the_value(tmp_path):
    f = tmp_path / "module.py"
    f.write_text("TOKEN = '" + _fake_key() + "'\n")
    hits = key_scan.scan([str(f)])
    assert _fake_key() not in repr(hits)
    out = subprocess.run(
        [sys.executable, "-c",
         "import importlib.util,sys;"
         f"s=importlib.util.spec_from_file_location('k',{SCRIPT!r});"
         "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
         f"m.scan=lambda p=None:[({str(f)!r},1,'ghp')];"
         "sys.exit(m.main())"],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 1
    assert _fake_key() not in out.stdout + out.stderr


def test_his_chats_are_never_opened():
    files = key_scan._tracked(key_scan.DEFAULT_ROOTS)
    assert not set(files) & key_scan.SKIP_FILES


def test_the_exit_code_says_which_of_the_three_things_happened(tmp_path):
    clean = tmp_path / "clean.py"
    clean.write_text("x = 1\n")
    dirty = tmp_path / "dirty.py"
    dirty.write_text("TOKEN = '" + _fake_key() + "'\n")
    assert key_scan.main([str(clean)]) == 0
    assert key_scan.main([str(dirty)]) == 1
    assert key_scan.main([str(tmp_path / "gone.py")]) == 2
    assert key_scan.main([]) == 2
