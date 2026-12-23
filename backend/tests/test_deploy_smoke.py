"""First-run deploy smoke test: the real entry point, a fake bot token, a
stub Telegram API and a mocked model. Message in -> model (mocked) -> reply
out, and a stranger gets nothing.

The work lives in stick/smoke.py so `python -m stick --smoke` runs the same
thing on a fresh VPS without a real token."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.smoke import run_smoke


@pytest.mark.timeout(240)
def test_deploy_path_end_to_end():
    result = run_smoke(timeout=150)
    assert result["ok"], (result["checks"], result["output"])
    assert result["reply"]
    assert "smoke test" in result["reply"].lower()
    for name, passed in result["checks"].items():
        assert passed, f"{name} failed: {result['output']}"
