"""The suite runs from backend/, and a run started at the repo root says so.

    cd backend && python -m pytest

Started at the repo root, the tests cannot import `solus` (it is
backend/solus, and backend is not on sys.path), so the first eight modules
fail to collect with a ModuleNotFoundError instead of one line naming where
to run them.
"""
import importlib.util

import pytest as _pytest


def pytest_sessionstart(session):
    if importlib.util.find_spec("solus") is not None:
        return
    raise _pytest.UsageError(
        "run the suite from backend/: cd backend && python -m pytest "
        "(started at the repo root, the tests cannot import solus, and eight "
        "modules fail to collect)")
