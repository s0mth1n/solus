"""The tests that run scripts/canfail.py never change the real stick/agent.py
while other tests are reading it (tests/private_tree.py says why)."""
import hashlib
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(HERE, "stick", "agent.py")


def _digest():
    try:
        with open(TARGET, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return "unreadable"


def test_a_killed_mutation_run_never_touches_the_real_agent_py():
    before = _digest()
    seen = set()
    done = threading.Event()

    def watch():
        while not done.is_set():
            seen.add(_digest())
            time.sleep(0.005)
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        p = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "-p", "no:randomly",
             "tests/test_canfail_restores_the_tree.py::"
             "test_a_run_killed_after_the_mutation_leaves_the_tree_clean"],
            cwd=HERE, capture_output=True, text=True, timeout=300)
    finally:
        done.set()
        t.join(5)
    assert p.returncode == 0, p.stdout[-800:]
    assert seen == {before}, (
        "the real agent.py changed while the mutation test ran: other "
        "workers reading it saw a truncated or mutated file")
