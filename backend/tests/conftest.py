import os, sys
sys.path.insert(0, os.path.dirname(__file__))


import pytest as _pytest


_CTXVARS = None
_CTX_CLEAN = {}


def _ctxvars():
    """Every module-level ContextVar the app reads."""
    global _CTXVARS
    if _CTXVARS is None:
        from solus import agent as A, llm as L, mirror as M, store as S
        from solus import usage as U
        _CTXVARS = [A._TURN_HIST, A._LOCK_HELD, A._PARK_CELL, A._TURN_TEXT,
                    A._TURN_MSG, L.WORKER_PREF, L.WORKER_MODEL, L.WORKER_LEVEL,
                    L.FRONT_REASONING, L.LIGHT_TURN, M._APP_ORIGIN, S.TURN_GEN,
                    S.TURN_SEQ, U.CTX]
        # captured before any test runs, so these are the real defaults
        for v in _CTXVARS:
            _CTX_CLEAN[v] = v.get()
    return _CTXVARS


@_pytest.fixture(autouse=True)
def _no_inherited_context():
    """No test inherits another test's ambient context.

    A ContextVar set by one test and not reset is inherited by whatever runs
    next in the same xdist worker. That is how worker_w3's park test passed
    here and returned "error: his message ... in your reply" on the verifier's
    box: the object-grounding guard read _TURN_TEXT, and the value came from
    a neighbour (12-11). The same mechanism is the state-leak REG: three
    test_core tests failed in 0.58s and were gone half an hour later.

    A test that needs a value states it; nothing carries over.
    """
    vars_ = _ctxvars()
    toks = [(v, v.set(_CTX_CLEAN[v])) for v in vars_]
    yield
    for v, t in reversed(toks):
        try:
            v.reset(t)
        except Exception:
            pass


@_pytest.fixture(autouse=True)
def _no_host_provider_keys(monkeypatch):
    """The machine's provider keys are not part of any test's world.

    sync_catalog() adds a "key-<slug>" provider for every provider key the
    environment holds, so on a box with NVIDIA_API_KEY set /v1/models came
    back with 6 entries where the test expects 4 - including "key-nvidia" with
    an empty model. It passed alone and failed in file order, and the
    difference was the machine rather than the code (verifier 12-12).

    A test that wants a key sets it itself; nothing inherits the host's.
    """
    try:
        from solus import providerenv as _pe
        keys = list(_pe.ENDPOINTS)
    except Exception:            # noqa: BLE001
        keys = []
    for k in keys:
        monkeypatch.delenv(k, raising=False)


@_pytest.fixture(autouse=True)
def _restore_tool_impls():
    """Some tests stub tools._IMPLS entries; never let that leak."""
    from solus import tools as _t
    saved = dict(_t._IMPLS)
    yield
    _t._IMPLS.clear()
    _t._IMPLS.update(saved)


def pytest_sessionstart(session):
    """26 PDF tests used to fail with a bare ModuleNotFoundError on a box
    without the runtime deps. Say what to install instead."""
    missing = []
    for mod, pkg in (("fpdf", "fpdf2"), ("httpx", "httpx"), ("yaml", "PyYAML")):
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        raise _pytest.UsageError(
            "missing runtime deps for the tests: " + ", ".join(missing)
            + ". Run: pip install -r requirements.txt pytest pytest-xdist")
