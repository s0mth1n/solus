"""No browser test launches Chromium on a fixed port (see tests/cdp_port.py:
two tests on one port under parallel workers made "Chromium did not start")."""
import os
import re

HERE = os.path.dirname(__file__)
FIXED = re.compile(r'Browser\(\s*endpoint\s*=\s*["\']http://127\.0\.0\.1:\d+["\']'
                   r'(?![^)]*autolaunch\s*=\s*False)', re.S)


def test_no_browser_test_launches_on_a_fixed_port():
    hits = []
    for name in sorted(os.listdir(HERE)):
        if not (name.startswith("test_") and name.endswith(".py")):
            continue
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            src = f.read()
        for m in FIXED.finditer(src):
            hits.append(f"{name}: {m.group(0)[:70]}")
    assert not hits, hits
