import os, sys
sys.path.insert(0, os.path.dirname(__file__))


import pytest as _pytest


_CTXVARS = None
_CTX_CLEAN = {}

# the umask the process started with, captured before any test can harden it
# (a test that calls privatefs.harden sets 077; the app object no longer does,
# row 140)
_UMASK_CLEAN = os.umask(0o022)
os.umask(_UMASK_CLEAN)


def _ctxvars():
    """Every module-level ContextVar the app reads."""
    global _CTXVARS
    if _CTXVARS is None:
        from stick import agent as A, llm as L, mirror as M, store as S
        from stick import usage as U
        _CTXVARS = [A._TURN_HIST, A._LOCK_HELD, A._PARK_CELL, A._TURN_TEXT,
                    A._TURN_MSG, L.WORKER_PREF, L.WORKER_MODEL, L.WORKER_LEVEL,
                    L.FRONT_REASONING, L.LIGHT_TURN, M._APP_ORIGIN, S.TURN_GEN,
                    S.TURN_SEQ, U.CTX]
        # captured before any test runs, so these are the real defaults
        for v in _CTXVARS:
            _CTX_CLEAN[v] = v.get()
    return _CTXVARS


@_pytest.fixture(autouse=True)
def _no_host_side_effects():
    """A test neither writes a live path nor leaves a process running.

    The machinery and the reasons are in tests/host_guard.py (12-19). First in
    this file on purpose: autouse fixtures are set up before the ones a test
    asks for, so this one's teardown runs after theirs, once every fixture has
    stopped what it started.
    """
    import host_guard as _hg
    hits_before = len(_hg.HITS)
    tag = _hg.new_tag()
    os.environ[_hg.TAG_VAR] = tag
    try:
        yield
    finally:
        os.environ.pop(_hg.TAG_VAR, None)
        left = _hg.reap(tag)
        hits = _hg.HITS[hits_before:]
        problems = []
        if hits:
            problems.append("it touched a live path (refused): " + "; ".join(
                f"{event} {path}" for event, path in hits))
        if left:
            problems.append("it left processes running (killed now): "
                            + "; ".join(left))
        if problems:
            _pytest.fail("\n".join(problems), pytrace=False)


@_pytest.fixture(autouse=True, scope="session")
def _suite_workspace_root(tmp_path_factory):
    """The suite never uses the host's real workspace folder.

    shellrun.workspace_root() defaults to /var/lib/stick-work, and on the
    deployed box that is the LIVE shell workspace: a test run there creates it,
    starts jobs whose output lands in it and leaves the box's real folder
    changed (12-19). The root is pinned here to a path that cannot exist - its
    parent is a regular file, so makedirs fails on any box, root or not - which
    is the state the test box already had by accident (it cannot create
    /var/lib/stick-work either).

    Not a temp folder that DOES exist: a writable root changes where a job's
    output goes (the workspace's .stick-out rather than the data folder's out/),
    and seven worker-process tests assert the data-folder shape. The point of
    this fixture is that a run touches no real folder, not that it supplies one.
    A test that needs a real workspace sets its own, as tests/test_workspace_root
    does when it clears the variable.
    """
    if os.environ.get("STICK_WORKSPACE_ROOT"):
        yield os.environ["STICK_WORKSPACE_ROOT"]
        return
    blocker = tmp_path_factory.mktemp("no-live-workspace") / "blocker"
    blocker.write_text("a file, so nothing can create a folder under it\n")
    root = str(blocker / "stick-work")
    os.environ["STICK_WORKSPACE_ROOT"] = root
    try:
        yield root
    finally:
        os.environ.pop("STICK_WORKSPACE_ROOT", None)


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
def _no_inherited_stop_marks():
    """A stopped task's scope does not outlive the test that stopped it.

    A stop marks the task's scope so a tool call already in flight cannot
    start a command after "Stopped" (12-18). The mark is process state, not a
    store row, and a task start is what clears it - so a test that stops a
    task it invented leaves "task:1" marked for whatever runs next.

    Measured: tests/test_egress.py passes alone (22 passed) and reds 2 of 22
    straight after tests/test_subagent_api.py, both with "exit 130 (stopped
    before it started)" - a network test failing because an earlier test
    stopped a task that never existed. Six tests in the stop, parent-close,
    subagent and stop-task files were leaving a mark behind.

    A real task start revives its own scope; a test that fabricates the id
    does not, so the state is cleared around every test instead.
    """
    from stick import shellrun as _sr
    for scope in list(getattr(_sr, "_STOPPED_SCOPES", ())):
        _sr.revive_scope(scope)
    yield
    for scope in list(getattr(_sr, "_STOPPED_SCOPES", ())):
        _sr.revive_scope(scope)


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
        from stick import providerenv as _pe
        keys = list(_pe.ENDPOINTS)
    except Exception:            # noqa: BLE001
        keys = []
    for k in keys:
        monkeypatch.delenv(k, raising=False)


@_pytest.fixture(autouse=True)
def _no_inherited_environment():
    """No test inherits another test's process environment.

    THE APP PINS THE PROCESS ENVIRONMENT ON PURPOSE (12-17): the deployed unit
    passes the config as argv[0] and `stick.__main__._pin_config_env` puts it
    in os.environ so every reader sees it. A test that calls that function
    leaves it behind, because monkeypatch cannot undo a write made after it
    took its snapshot - measured: after tests/test_shell_isolation.py ran,
    STICK_CONFIG still pointed at a temp config whose contents were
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
def _close_what_a_test_built(request):
    """A test's app and its scripted server do not outlive the test.

    make_app builds a real Stick and a real MockLLMServer, and nothing closed
    either one: MockLLMServer appended itself to test_core.SERVERS and no
    fixture ever drained that list, and no test closed the app it built. So a
    whole file's worth of live HTTP servers and open stores stayed in the
    process for every test after it.

    WHAT THIS DOES NOT FIX, measured (12-18) at 627f191 and again here:
    test_bg_process_list.py followed by test_backupcheck.py is still red, and
    test_core.py still stalls at 74% of its own file. The red turned out to be
    an inherited umask (see _no_inherited_umask) and the stall is still
    unexplained. This is a leak closed, not a symptom fixed, and it is landed
    separately for that reason.

    A TASK THE TEST STARTED IS JUDGED BEFORE THE CLOSE (12-21). Closing the
    store is what turns a leaked task into a lost write: the task keeps going,
    writes to a closed database, sqlite3 raises `ProgrammingError: Cannot
    operate on a closed database`, and asyncio reports it on the loop's own
    handler where pytest does not read it - so the test passed, the write is
    gone, and the next test in the file is the one a reader blames (issue
    #396 is that shape; the arms in tests/host_guard.py make it visible, and
    neither claims #396's cause). So the snapshot is taken before the test
    runs, the tasks still running are named and cancelled before the store
    close, and a loop error a task reported under this test's tag fails it
    with the exception's own text.

    The socket is released as well as the serve_forever loop, so a later test
    cannot find a port still held. Both closers are best-effort: a teardown
    that raises would hide the test's own result - which is why the two
    findings below are collected and raised once, at the end.
    """
    import host_guard as _hg
    # THE BEFORE-PICTURE HANGS ON THE ITEM, NOT ON THE TAG (12-21): the tag is
    # set by _no_host_side_effects, and under this pytest that fixture's setup
    # runs AFTER this one's, so a tag read here is empty. The item is the same
    # object in the fixture and in the report hook either way.
    request.node._stick_tasks_before = _hg.tasks_snapshot()
    yield
    problems = []
    before = getattr(request.node, "_stick_tasks_before", None)
    if before is not None:
        # the call phase never reported - a setup error, or a file whose test
        # body never ran - so nothing has judged this test's tasks yet
        problems.extend(_leaked_task_problems(
            before, os.environ.get(_hg.TAG_VAR, "")))
    try:
        import test_core as _tc
    except Exception:            # a file that never imported the harness
        _tc = None
    for srv in list(getattr(_tc, "SERVERS", [])):
        for closer in (getattr(srv, "stop", None),
                       getattr(getattr(srv, "httpd", None), "server_close", None)):
            if closer is None:
                continue
            try:
                closer()
            except Exception:    # noqa: BLE001 - already stopped
                pass
    getattr(_tc, "SERVERS", []).clear()
    for app in list(getattr(_tc, "APPS", [])):
        store = getattr(app, "store", None)
        if store is not None:
            try:
                store.close()
            except Exception:    # noqa: BLE001 - already closed
                pass
    getattr(_tc, "APPS", []).clear()
    if problems:
        _pytest.fail("\n".join(problems), pytrace=False)


@_pytest.fixture(autouse=True)
def _no_inherited_umask():
    """No test inherits another test's process umask.

    THE APP HARDENS THE PROCESS UMASK ON PURPOSE: stick/agent.py's app turn
    calls privatefs.harden(), which sets umask 077 so every file the daemon
    writes is private. In a shared pytest process that lands on every test
    after the first one that runs a turn - measured (12-18): after
    tests/test_bg_process_list.py the process umask is 0o77, and alone it is
    0o22. That is what made
    test_backupcheck::test_a_pre_migration_copy_is_written_for_the_app_to_own
    red in file order and green on its own: the copy came out 0600 already, so
    the writer had nothing to hand over and the assertion on the chown call
    failed.

    A test that needs a umask sets it itself; nothing carries over.
    """
    os.umask(_UMASK_CLEAN)
    yield
    os.umask(_UMASK_CLEAN)


@_pytest.fixture(autouse=True)
def _no_inherited_page_cache():
    """No test reads a page another test fetched (12-19).

    web_fetch keeps the pages of one ask for a few minutes (tools._FETCH_CACHE,
    keyed on the URL and the owner's ask). Tests fake the GET per test and
    reuse the same URLs and an empty ask, so without this a test is handed
    its neighbour's fake page and never calls its own fake."""
    from stick import tools as _t
    for name in ("_FETCH_CACHE", "_FETCH_INFLIGHT"):
        getattr(_t, name, {}).clear()
    yield
    for name in ("_FETCH_CACHE", "_FETCH_INFLIGHT"):
        getattr(_t, name, {}).clear()


@_pytest.fixture(autouse=True)
def _restore_tool_impls():
    """Some tests stub tools._IMPLS entries; never let that leak."""
    from stick import tools as _t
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
    """A script violation is the test's failure, in the call phase.

    SO IS A TASK THE TEST LEFT RUNNING (12-21), for the reason above it: a
    teardown that raises is reported as "1 passed, 1 error", and a run whose
    line reads as a pass is the blindness in a new place. The call phase is
    also the last moment before the store close, which is what turns a leaked
    task into a lost write - so the leak is named and cancelled HERE, and the
    fixture's teardown only closes what the test built.
    """
    outcome = yield
    report = outcome.get_result()
    if call.when != "call":
        return
    said = []
    import host_guard as _hg
    tag = os.environ.get(_hg.TAG_VAR, "")
    before = getattr(item, "_stick_tasks_before", None)
    if before is not None:
        del item._stick_tasks_before        # judged once, here or in teardown
        said.extend(_leaked_task_problems(before, tag))
    _hg.note_test(tag, getattr(item, "nodeid", ""))
    mod = sys.modules.get("test_core")
    bad = ([(srv, v) for srv in mod.SERVERS for v in srv.violations]
           if mod is not None else [])
    if bad:
        said.append(
            "a turn made a model call its script did not answer for (keyed "
            "scripts answer per inbound message id):\n"
            + "\n".join(f"  {v}  (script={srv.script!r})" for srv, v in bad))
    if not said:
        return
    report.outcome = "failed"
    report.longrepr = "\n".join(said)


def _leaked_task_problems(before: dict, tag: str) -> list:
    """What a test left running, named and cancelled; plus what it reported.

    The cancel comes first so the store close a few lines later cannot turn a
    leaked task into the swallowed ProgrammingError this exists to name, and
    both arms are read here rather than in the fixture: a leaked task is the
    test's FAILURE, and a fixture that raises in teardown only makes an error.
    """
    import host_guard as _hg
    said = []
    leaked = _hg.tasks_leaked(before)
    if leaked:
        for _where, task in leaked:
            _hg.cancel(task)
        said.append(
            "it left tasks running (cancelled now, before the store close "
            "that would have lost their writes): "
            + "; ".join(where for where, _t in leaked))
    for _tag, where, text in (_hg.task_faults(tag) if tag else []):
        said.append(f"a task it started failed after it: {text} ({where})")
    return said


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
    # the live-path guard is armed before any test can run (tests/host_guard.py)
    import host_guard as _hg
    _hg.arm()
    # the slow marker is registered here, in the one configure hook this file
    # has: a second def of the same name would replace this one and take the
    # tool-reach counter with it (it did, for one branch on 12-17)
    config.addinivalue_line(
        "markers", "slow: pays a real soak or install; excluded from the "
                   "default run, runnable by name or with STICK_RUN_SLOW=1")
    from stick import tools as _t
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


# THE REACH CHECK UNDER XDIST (main 12-19). REACHED_TOOLS is per process, and
# under `pytest -n N` (the gate's and the owner's usual run) each worker sees
# only the tool calls of its own share of the tests. The check in
# tests/test_zz_impls_reached.py ran inside one worker and judged that share
# as if it were the suite: on a -n 4 run it named ~85 tools as unreached that
# other workers had reached. So a worker now ships what it saw to the
# controller, the in-worker check steps aside, and the controller judges the
# union of every worker's calls once the run is over. A serial run is
# unchanged: the test itself still judges there.
REACH_MIN_ITEMS = 500           # below this the run is not the suite
_REACH_NODES = {"started": 0, "reports": []}
_REACH_FINDING: list = []

# ---- what a loop reported after its test was over ----------------------
# The snapshot arm judges a leaked task at teardown; a task that dies LATER
# (when the loop finally closes, or when its last reference goes) is reported
# by the loop's handler with the test that started it already finished, so it
# cannot fail that test in place. It is still that test's failure, and it is
# named here rather than pinned on whichever test happened to be running.
_TASK_NODES: list = []          # worker reports, controller side
_TASK_FINDING: list = []


def task_verdict(rows: list):
    """(head, line) for the faults no test was still running to receive."""
    if not rows:
        return None, ""
    said = "; ".join(f"{node}: {text} ({where})" for node, where, text in rows)
    return ("FAILED",
            "a task a test left running failed after its test was over, so "
            "that test reported a result it never established: " + said)


def judge_task_faults(session, rows: list) -> None:
    """A fault a test was no longer running for still fails the run."""
    head, line = task_verdict(rows)
    if head is None:
        return
    _TASK_FINDING.append((head, line))
    if session.exitstatus == _pytest.ExitCode.OK:
        session.exitstatus = _pytest.ExitCode.TESTS_FAILED


def reach_verdict(started: int, reports: list):
    """(unreached, why) for the union of the workers' reports.

    unreached is a sorted list (empty when everything was reached) or None
    when the run cannot be judged, with why saying so. A worker that crashed
    or never reported took its calls with it, and judging without them would
    name tools as unreached that a test did reach."""
    if not reports:
        return None, "no worker reported"
    items = max(int(r.get("items", 0)) for r in reports)
    if items < REACH_MIN_ITEMS:
        return None, f"{items} tests: not the whole suite"
    if len(reports) != started:
        return None, (f"{len(reports)} of {started} workers reported their "
                      "tool calls: a crashed worker's calls are lost")
    reached, impls = set(), set()
    for r in reports:
        reached.update(r.get("reached", ()))
        impls.update(r.get("impls", ()))
    return sorted(impls - reached), ""


@_pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    # controller side: one per worker started, restarts included
    _REACH_NODES["started"] += 1


@_pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    out = getattr(node, "workeroutput", None) or {}
    if "stick_reach" in out:
        _REACH_NODES["reports"].append(out["stick_reach"])
    for row in out.get("stick_task_faults") or ():
        _TASK_NODES.append(tuple(row))


def pytest_sessionfinish(session, exitstatus):
    import host_guard as _hg
    out = getattr(session.config, "workeroutput", None)
    if out is not None:                 # a worker: ship what it saw
        from stick import tools as _t
        out["stick_reach"] = {"items": len(getattr(session, "items", ())),
                              "reached": sorted(REACHED_TOOLS),
                              "impls": sorted(_t._IMPLS)}
        out["stick_task_faults"] = _hg.late_faults()
        return
    judge_task_faults(session, _hg.late_faults() + _TASK_NODES)
    if not _REACH_NODES["started"]:     # serial: the test judged already
        return
    unreached, why = reach_verdict(_REACH_NODES["started"],
                                   _REACH_NODES["reports"])
    if unreached is None:
        if not why.endswith("not the whole suite"):
            _REACH_FINDING.append(("could not judge", why))
        return
    if unreached:
        _REACH_FINDING.append((
            "FAILED", "these tools have an impl that no test reaches, so "
            "nothing would notice if the wiring disappeared: "
            + ", ".join(unreached)))
        if session.exitstatus == _pytest.ExitCode.OK:
            session.exitstatus = _pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter):
    for head, line in _TASK_FINDING:
        terminalreporter.section("a task a test left running is that test's "
                                 "failure", red=head == "FAILED")
        terminalreporter.write_line(f"{head}: {line}")
    for head, line in _REACH_FINDING:
        terminalreporter.section("every registered impl is reached (all "
                                 "workers)", red=head == "FAILED")
        terminalreporter.write_line(f"{head}: {line}")


# A SLOW TEST IS EXCLUDED BY DEFAULT, AND RUNNABLE BY NAME (main 12-17).
# The only `slow` test pays the deploy's real 120-second soak, which is the
# point of it: it exists so the property the rehearsals stopped paying is still
# held by something. Nobody should meet it in a normal run, and nobody should
# have to edit a file to ask for it - naming it, or STICK_RUN_SLOW=1, is enough.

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
    if os.environ.get("STICK_RUN_SLOW") == "1":
        return
    skip = _pytest.mark.skip(reason="slow: name it, or set STICK_RUN_SLOW=1")
    for item in items:
        if "slow" in item.keywords and not _named_this_run(config, item):
            item.add_marker(skip)


@_pytest.fixture
def proven_sandbox(monkeypatch):
    """This test is about the approval card, so it states the box the card
    exists on: one whose sandbox is proven.

    WHY THIS EXISTS (main 12-19). Since 12-16 a network command is carded AND
    confined, and on a box that cannot prove its sandbox there is nothing to
    confine it to, so the card is never offered: the command is refused with
    "this box cannot prove its sandbox" before any approval exists
    (shellrun.network_needs_a_sandbox, asked in agent.py where the card is
    built and in tools.py where the command runs). The card tests were written
    on a laptop with bubblewrap and silently assumed that box. On a box with
    no bubblewrap - this CI box, likely his VPS - 23 of them failed on the
    refusal, which is the product being right and the tests asking the wrong
    question of it.

    Only the card question is answered here. sandbox_state() is left alone,
    so the runner's own guard still stands: an approved network command on a
    box that cannot confine it is still refused when it reaches shellrun.run
    (pinned in tests/test_egress.py). The refusal itself, on a box with no
    proven sandbox, is pinned through the card path in tests/test_risk.py and
    tests/test_shell_network_gate.py, and through the run path in
    tests/test_egress.py.
    """
    from stick import shellrun as _sr
    # it takes the loaded config since 12-19 (limits.shell_network_unsandboxed
    # reaches the card gate); a stub without the argument raised TypeError,
    # which the gate reads as "unmeasurable", and refused the card again
    monkeypatch.setattr(_sr, "network_needs_a_sandbox",
                        lambda cfg=None: False)
    yield


def hooks_can_run(probe) -> tuple:
    """(True, "") when a hook fires in `probe`, else (False, why not).

    The probe is a real repository with a pre-commit that writes a file: the
    only honest way to know whether hooks run on this box.
    """
    import subprocess as _sp
    marker = probe / "ran"
    hook = probe / ".git" / "hooks" / "pre-commit"
    for args in (["init", "-q", str(probe)],
                 ["-C", str(probe), "config", "user.email", "t@t"],
                 ["-C", str(probe), "config", "user.name", "t"]):
        _sp.run(["git"] + args, check=False, capture_output=True, text=True)
    try:
        (probe / "a.txt").write_text("x", encoding="utf-8")
        _sp.run(["git", "-C", str(probe), "add", "a.txt"], check=False,
                capture_output=True, text=True)
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\necho ran > %s\n" % marker,
                        encoding="utf-8")
        hook.chmod(0o755)
    except OSError as e:
        return False, "no hooks directory to install into: %s" % e
    _sp.run(["git", "-C", str(probe), "commit", "-q", "-m", "probe"],
            check=False, capture_output=True, text=True)
    if not marker.exists():
        return False, ("git hooks do not run on this box even with "
                       "GIT_CONFIG_PARAMETERS removed")
    return True, ""


@_pytest.fixture
def hooks_live(tmp_path, monkeypatch):
    """A box where a git hook actually runs, or a skip that says why not.

    THE BOX DISABLES HOOKS IN THE ENVIRONMENT (12-19): it carries
    `GIT_CONFIG_PARAMETERS='core.hookspath=/dev/null'`, and git honours that
    for every call in every repository, so a hook never fires here and a test
    that installs one and asserts anything about it is green on nothing.

    This fixture removes the variable and then proves the hook fires with a
    plain commit in a scratch repo. A test that needs a hook to run asks for
    this fixture; a box that cannot run hooks says so in the skip message
    instead of passing quietly.
    """
    for name in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)
    probe = tmp_path / "_hooks_live"
    probe.mkdir()
    ok, why = hooks_can_run(probe)
    if not ok:
        _pytest.skip(why + ", so a hook test here would pass on nothing")
    yield probe
