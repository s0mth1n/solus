import os, sys
sys.path.insert(0, os.path.dirname(__file__))


import pytest as _pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live: reaches the public internet, so a normal run must not depend "
        "on it. The gate runs -m \"not live\"; see docs/TESTING.md.")


# ---- the leak guard -------------------------------------------------------
# Declared before every other autouse fixture on purpose: pytest sets fixtures
# up in declaration order and tears them down in reverse, so this one tears
# down LAST - after the env and registry restores have run. Anything still
# different from the session's starting state at that moment was left by the
# test that just finished, and the failure names it.
_SESSION_ENV = None
_SESSION_SHARED = None
# pytest and coverage manage their own variables during a test
_ENV_IGNORE = ("PYTEST_", "COVERAGE_")


def env_view() -> dict:
    return {k: v for k, v in os.environ.items()
            if not k.startswith(_ENV_IGNORE)}


def state_diff(env_now: dict, env_was: dict, shared_now: list,
               shared_was: list) -> list:
    """What a finished test left behind, as plain sentences."""
    out = []
    for k in sorted(set(env_now) - set(env_was)):
        out.append(f"env {k} was added")
    for k in sorted(set(env_was) - set(env_now)):
        out.append(f"env {k} was removed")
    for k in sorted(set(env_now) & set(env_was)):
        if env_now[k] != env_was[k]:
            out.append(f"env {k} changed")
    for (obj, now), (_, was) in zip(shared_now, shared_was):
        if now != was:
            name = f"{type(obj).__module__}.{type(obj).__name__}"
            added = set(now) - set(was) if isinstance(now, (set, dict)) else []
            out.append(f"{name} differs ({len(now)} vs {len(was)}"
                       + (f", added {sorted(map(str, added))[:3]}" if added
                          else "") + ")")
    return out


# ---- filesystem leaks -----------------------------------------------------
# tempfile.mkdtemp() under /tmp is never cleaned up by the tests that call it,
# so a suite run leaves a directory behind per call - 14 of them across six
# files, and every run adds more. Track what each test creates and remove it
# when the test ends; the hook below then fails anything that still left a
# path, so a new one shows up as a red instead of as disk.
import shutil as _shutil
import tempfile as _tempfile

_CREATED = []
_MKDTEMP = _tempfile.mkdtemp
_MKSTEMP = _tempfile.mkstemp


def _tracked_mkdtemp(*a, **k):
    path = _MKDTEMP(*a, **k)
    _CREATED.append(path)
    return path


def _tracked_mkstemp(*a, **k):
    fd, path = _MKSTEMP(*a, **k)
    _CREATED.append(path)
    return fd, path


_tempfile.mkdtemp = _tracked_mkdtemp
_tempfile.mkstemp = _tracked_mkstemp

_TMP_IGNORE = ("pytest-", "tool-async")


def tmp_view() -> set:
    try:
        return {n for n in os.listdir("/tmp")
                if not n.startswith(_TMP_IGNORE)}
    except OSError:
        return set()


def clean_created(paths: list) -> list:
    """Remove what a test made with tempfile; return what would not go."""
    stuck = []
    for path in paths:
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                _shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass
        if os.path.exists(path):
            stuck.append(path)
    return stuck


_PRE = {}


@_pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """What the world looked like before this test touched it."""
    _PRE["env"] = env_view()
    _PRE["shared"] = snapshot_shared()
    _PRE["tmp"] = tmp_view()
    _PRE["made"] = len(_CREATED)


@_pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    """Nothing a test leaves behind survives it, and this says so when it does.

    A hook rather than a fixture: hooks run after every fixture teardown, so
    this sees the state the next test would inherit, whatever order the
    fixtures happened to run in. The env and registry fixtures put state back;
    this is the guard that they still do, and it fails the test that leaked
    rather than letting the next file discover it as a mystery red.
    """
    if not _PRE:
        return
    made = _CREATED[_PRE.get("made", len(_CREATED)):]
    stuck = clean_created(made)
    now_env = env_view()
    now_shared = snapshot_shared()
    left = state_diff(now_env, _PRE["env"], now_shared, _PRE["shared"])
    new_paths = sorted(tmp_view() - _PRE.get("tmp", set()))
    if new_paths:
        left.append("files left under /tmp: " + ", ".join(new_paths[:5]))
    if stuck:
        left.append("tempfile paths that would not go: " + ", ".join(stuck[:3]))
    if left:
        _PRE.clear()
        _pytest.fail(
            f"{item.nodeid} left process state behind: "
            + "; ".join(left[:5]), pytrace=False)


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


# module-level containers that tests mutate in place. Pattern tables are
# constants and are not here; these are the registries a test writes into and
# a later test then reads.
_SHARED_CONTAINERS = (
    ("solus.redact", "_LITERALS"),      # registered secrets, redacted on egress
    ("solus.reacts", "SEEN"),
    ("solus.reacts", "DECISIONS"),
    ("solus.silence", "REGISTRY"),
    ("solus.loops", "LOOPS"),
    ("solus.egress", "_STATS"),
    ("solus.phone", "_REF"),
    ("solus.phone", "_GLOBALS"),
    ("solus.rollup", "_last_flush"),
    ("solus.cmdhist", "_SECRETS"),
)


def snapshot_shared() -> list:
    """A copy of every shared registry that exists right now."""
    import importlib
    out = []
    for mod_name, attr in _SHARED_CONTAINERS:
        try:
            obj = getattr(importlib.import_module(mod_name), attr)
        except Exception:            # noqa: BLE001 - a module may not import
            continue
        out.append((obj, type(obj)(obj)))
    return out


def restore_shared(snap: list) -> None:
    """Put each registry back the way the snapshot says it was, in place, so
    code that already holds a reference to the container sees the old value."""
    for obj, saved in snap:
        if isinstance(obj, set):
            obj.clear()
            obj.update(saved)
        elif isinstance(obj, dict):
            obj.clear()
            obj.update(saved)
        elif isinstance(obj, list):
            obj[:] = saved


@_pytest.fixture(autouse=True)
def _registries_are_restored():
    """No test leaves an entry in a module-level registry for the next one.

    Same class as the env leak and the loop policy: a registered secret is
    redacted from every later test's text, and a react decision left in
    reacts.DECISIONS changes what the next file sees. The registries are put
    back in place, so anything already holding one sees the old contents.
    """
    snap = snapshot_shared()
    yield
    restore_shared(snap)


def restore_env(before: dict) -> None:
    """Put os.environ back the way `before` says it was.

    Split out of the fixture so it can be tested without depending on which
    test ran first."""
    for k in list(os.environ):
        if k not in before:
            del os.environ[k]
    for k, v in before.items():
        if os.environ.get(k) != v:
            os.environ[k] = v


@_pytest.fixture(autouse=True)
def _env_is_restored():
    """No test leaves an environment variable set for the file after it.

    The process is shared by every test in a run, and a direct
    `os.environ["X"] = ...` outlives the test that made it: 66 tests in this
    suite touch an imported module, os.environ or a global registry, and 44
    of them never set the same target twice - so nothing puts it back.
    monkeypatch restores its own writes; this covers the rest, which is the
    same class as the ContextVar leak above and shows up the same way, as a
    false red in whatever file happens to run next.
    """
    before = dict(os.environ)
    yield
    restore_env(before)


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
