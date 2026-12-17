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
def _no_inherited_environment():
    """No test inherits another test's process environment.

    THE APP PINS THE PROCESS ENVIRONMENT ON PURPOSE (12-17): the deployed unit
    passes the config as argv[0] and `solus.__main__._pin_config_env` puts it
    in os.environ so every reader sees it. A test that calls that function
    leaves it behind, because monkeypatch cannot undo a write made after it
    took its snapshot - measured: after tests/test_shell_isolation.py ran,
    SOLUS_CONFIG still pointed at a temp config whose contents were
    `limits: shell_sandbox_required: true`.

    What that cost: every later test in the process had
    `shellrun.require_sandbox()` True, so `shellrun.run(require=None)` computed
    must=True and, on a box that cannot prove a sandbox, the command was
    refused BEFORE it ran. The sentence went into `note`, the output file was
    empty, and test_landlock_network::test_the_flag_is_what_decides_it - which
    asserts on the output only - failed on an empty read for a reason nothing
    in the failure named. It looked like a wall bug.

    A test that needs a value sets it; nothing carries over.
    """
    before = dict(os.environ)
    yield
    for key in [k for k in os.environ if k not in before]:
        del os.environ[key]
    for key, value in before.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


@_pytest.fixture(autouse=True)
def _restore_tool_impls():
    """Some tests stub tools._IMPLS entries; never let that leak."""
    from solus import tools as _t
    saved = dict(_t._IMPLS)
    yield
    _t._IMPLS.clear()
    _t._IMPLS.update(saved)


@_pytest.fixture(autouse=True)
def _a_turn_cannot_outgrow_its_script():
    """A turn that made more model calls than it was scripted for FAILS.

    The scripted model answers per inbound turn now (test_core._TURN_KEY), so
    a turn can only consume the answers written for its own message. When it
    asks for one more - the claim-without-call retry is the usual reason - the
    mock records a violation on its own thread, where an exception would only
    kill that one request. This fixture starts each test with an empty record
    and the hook below turns whatever it holds into the test's own FAILURE.

    A failure, not a teardown error: the whole defect was that an overrun turn
    quietly took the NEXT turn's answer and the suite called it green, so a
    run that ends "1 passed, 1 error" would be the same blindness in a new
    place. Only keyed scripts can be checked this way - a lane-ordered list has
    no per-turn owner to compare against, which is why the 51 fixtures that
    scripted two answers for one or two turns were migrated rather than
    tolerated.
    """
    mod = sys.modules.get("test_core")
    if mod is not None:
        mod.SERVERS.clear()
    yield


@_pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A script violation is the test's failure, in the call phase."""
    outcome = yield
    report = outcome.get_result()
    if call.when != "call":
        return
    mod = sys.modules.get("test_core")
    if mod is None:
        return
    bad = [(srv, v) for srv in mod.SERVERS for v in srv.violations]
    if not bad:
        return
    report.outcome = "failed"
    report.longrepr = (
        "a turn made a model call its script did not answer for (keyed "
        "scripts answer per inbound message id):\n"
        + "\n".join(f"  {v}  (script={srv.script!r})" for srv, v in bad))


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


# ---- which tools does any test actually reach? -------------------------
# scripts/count_tools.py proves every offered tool has an impl. It cannot see
# an impl that nothing ever calls, which is how react sat unreachable for a
# night: the handler existed and no path reached it. This counter closes the
# other end - every name in _IMPLS that no test reaches shows up in
# tests/test_zz_impls_reached.py (12-17).
REACHED_TOOLS: set[str] = set()


def pytest_configure(config):
    # the slow marker is registered here, in the one configure hook this file
    # has: a second def of the same name would replace this one and take the
    # tool-reach counter with it (it did, for one branch on 12-17)
    config.addinivalue_line(
        "markers", "slow: pays a real soak or install; excluded from the "
                   "default run, runnable by name or with SOLUS_RUN_SLOW=1")
    from solus import tools as _t
    if getattr(_t, "_reach_counted", False):
        return
    _orig = _t.run_tool

    async def _counting(name, args, ctx, app=None, **kw):
        # **kw so a caller can pass the new origin (row 61) through the
        # counting wrapper without the wrapper silently dropping it
        REACHED_TOOLS.add(str(name))
        return await _orig(name, args, ctx, app, **kw)
    _t.run_tool = _counting
    _t._reach_counted = True


# A SLOW TEST IS EXCLUDED BY DEFAULT, AND RUNNABLE BY NAME (main 12-17).
# The only `slow` test pays the deploy's real 120-second soak, which is the
# point of it: it exists so the property the rehearsals stopped paying is still
# held by something. Nobody should meet it in a normal run, and nobody should
# have to edit a file to ask for it - naming it, or SOLUS_RUN_SLOW=1, is enough.

def _named_this_run(config, item) -> bool:
    """True only when the run named THIS item's file, or this item by id.

    A substring of the joined arguments is not the same question (main 12-17):
    "rehearsal" is in tests/test_rollback_rehearsal.py, so selecting that file
    used to un-skip every slow test in the run - and that is exactly the file a
    gate selects while it is already fighting the soak's wall clock. A path
    names the slow test only when it IS the slow test's file; a directory names
    nothing in particular, and a node id names the item it starts with.
    """
    path = os.path.abspath(str(getattr(item, "path", "") or
                               getattr(item, "fspath", "") or ""))
    nodeid = str(getattr(item, "nodeid", "") or "")
    for arg in (config.args or []):
        node = str(arg).split("::")[0]
        if os.path.exists(node):
            if os.path.isfile(node) and os.path.abspath(node) == path:
                return True
            continue          # a directory names no single test
        if nodeid and (nodeid == str(arg) or nodeid.startswith(str(arg) + "::")):
            return True
    return False


def pytest_collection_modifyitems(config, items):
    if os.environ.get("SOLUS_RUN_SLOW") == "1":
        return
    skip = _pytest.mark.skip(reason="slow: name it, or set SOLUS_RUN_SLOW=1")
    for item in items:
        if "slow" in item.keywords and not _named_this_run(config, item):
            item.add_marker(skip)
