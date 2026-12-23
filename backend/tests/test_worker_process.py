"""limits.worker_process_mode: a job runs as its own subprocess - cwd its
scratch, a scrubbed env, its own session; a timeout kills the whole
process group. auto enables it from ~1.5 GB RAM (never on the Nano)."""
import asyncio
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_core import MockLLMServer, FakeTG, run  # noqa: E402

from stick import config as configmod  # noqa: E402
from stick.agent import Stick  # noqa: E402
from stick.llm import LLM  # noqa: E402
from stick.store import Store  # noqa: E402


def _proc_app(tmp_path, script, mode="on"):
    """A Stick whose config really comes from a yaml file, so the worker
    subprocess reloads the exact same chain (the mock's URL included)."""
    srv = MockLLMServer(script)
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("\n".join([
        "paths:",
        f"  data: {tmp_path}",
        "telegram:",
        "  enabled: true",
        "  token_env: STICK_TG_TOKEN_TEST",
        "  allowed_users: [1]",
        "providers:",
        "  - name: p1",
        f"    base_url: {srv.url}",
        "    api_key_env: K1",
        "    model: m1",
        "limits:",
        "  worker_timeout: 30",
        f"  worker_process_mode: {mode}",
    ]) + "\n")
    os.environ["K1"] = "test"
    os.environ["STICK_TG_TOKEN_TEST"] = "test"
    cfg = configmod.load(str(cfg_path))
    cfg.require_search = False
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    return app, srv


def test_worker_subprocess_runs_and_reports(tmp_path):
    script = {"worker": [
        {"tool_calls": [("shell", {"command": "echo hello"})]},
        {"content": "the echo said hello"}]}
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("say hello", "run echo hello and say what it printed")

    async def go():
        await app._worker_subprocess(tid, "say hello",
                                     "run echo hello and say what it printed")
        return await asyncio.wait_for(app.results.get(), 10)

    res = run(go())
    assert res["ok"], res
    assert res["task_id"] == tid
    assert "hello" in res["text"]
    assert app.store.task_get(tid)["status"] == "done"
    srv.stop()


def test_worker_subprocess_delivers_scratch_files(tmp_path):
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "out/notes.txt",
                                        "content": "from the child"})]},
        {"tool_calls": [("shell", {"command": "cat out/notes.txt"})]},
        {"content": "wrote and checked notes.txt"}]}
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("write notes", "write out/notes.txt")

    async def go():
        await app._worker_subprocess(tid, "write notes",
                                     "write out/notes.txt")
        return await asyncio.wait_for(app.results.get(), 10)

    res = run(go())
    assert res["ok"], res
    # the child's writes landed in its own scratch, readable by the parent
    path = tmp_path / "out" / f"w{tid}" / "notes.txt"
    assert path.exists(), os.listdir(tmp_path / "out")
    assert path.read_text() == "from the child"
    srv.stop()


def test_worker_subprocess_timeout_kills_the_group(tmp_path):
    script = {"worker": [
        {"tool_calls": [("shell", {"command": "sleep 31337"})]},
        {"content": "never reached"}]}
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("hang", "sleep forever")

    async def go():
        await asyncio.wait_for(app._worker_subprocess(tid, "hang",
                                                      "sleep forever"),
                               timeout=5)

    try:
        try:
            run(go())
            raised = False
        except (TimeoutError, asyncio.TimeoutError):
            raised = True
        assert raised
        # no orphaned child or grandchild: the pgroup kill got the sleep too
        out = subprocess.run(["pgrep", "-f", "^sleep 31337$"],
                             capture_output=True, text=True)
        alive = [p for p in out.stdout.split()
                 if p.strip() and int(p) != os.getpid()]
        assert not alive, f"stray processes: {alive}"
    finally:
        # A FAILED OR INTERRUPTED RUN MUST NOT LEAVE THE SLEEP BEHIND (12-19):
        # the check above reports a stray, and a run that is killed never
        # reaches it at all - the suite was found holding a sleep 31337 after
        # it exited. Clean up whatever is still there, so the check cannot
        # become the leak it exists to catch.
        # anchored: an unanchored pattern also matches any process whose
        # command line merely mentions the sleep, this test's own runner
        # included
        subprocess.run(["pkill", "-f", "^sleep 31337$"], capture_output=True)
        srv.stop()


def test_worker_process_mode_auto_derivation(tmp_path, monkeypatch):
    app, srv = _proc_app(tmp_path, {"worker": []}, mode="auto")
    import stick.agent as agent_mod
    monkeypatch.setattr(agent_mod, "_mem_total_mb", lambda: 512)
    assert not app._worker_proc_on()       # the Nano: stays in-process
    monkeypatch.setattr(agent_mod, "_mem_total_mb", lambda: 2048)
    assert app._worker_proc_on()
    app.cfg.worker_process_mode = "off"
    assert not app._worker_proc_on()
    app.cfg.worker_process_mode = "on"
    monkeypatch.setattr(agent_mod, "_mem_total_mb", lambda: 512)
    assert app._worker_proc_on()
    srv.stop()


def test_worker_subprocess_file_done_registers(tmp_path):
    """file_done in a subprocess worker must register for delivery and the
    task must end done - regression for the live fold where process-mode
    jobs ended failed with files present in the scratch."""
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "out/notes.txt",
                                        "content": "from the child"})]},
        {"tool_calls": [("file_done", {"path": "out/notes.txt"})]},
        {"content": "notes.txt is written and marked for delivery, it says hi"}]}
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("write notes file",
                                "write out/notes.txt and send me the file")

    async def go():
        await app._worker_subprocess(tid, "write notes file",
                                     "write out/notes.txt and send me the file")
        return await asyncio.wait_for(app.results.get(), 10)

    res = run(go())
    assert res["ok"], res
    assert res["files"], res
    assert app.store.task_get(tid)["status"] == "done"
    srv.stop()


def test_file_done_survives_the_artifact_filter(tmp_path):
    """An asked-for file with a report-y name and no 'txt' in the ask:
    _internal_artifact must not drop what file_done registered, and the
    no-file retry must not fire (live: file delivered then failed)."""
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "job_report.txt",
                                        "content": "ALPHA"})]},
        {"tool_calls": [("file_done", {"path": "job_report.txt"})]},
        {"content": "the report file is written and marked for delivery"}]}
    brief = "save ALPHA to a file and send it to me"
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("save alpha", brief)

    async def go():
        await app._worker_subprocess(tid, "save alpha", brief)
        return await asyncio.wait_for(app.results.get(), 10)

    res = run(go())
    assert res["ok"], res
    assert res["files"], res
    assert any(f.endswith("job_report.txt") for f in res["files"])
    assert app.store.task_get(tid)["status"] == "done"
    srv.stop()


def test_registered_files_recovered_from_task_events(tmp_path):
    """A retry's fresh ctx has no files; the file_done rows in the shared
    store still resolve to the file in the task scratch."""
    app, srv = _proc_app(tmp_path, {"worker": []})
    tid = app.store.task_create("t", "b")
    scratch = tmp_path / "out" / f"w{tid}"
    scratch.mkdir(parents=True)
    (scratch / "job_report.txt").write_text("ALPHA")
    app.store.task_event_add(tid, "file", "file_done", True, "job_report.txt")
    got = app._task_registered_files(tid)
    assert got == [str(scratch / "job_report.txt")], got
    srv.stop()


def test_worker_process_mode_yaml_bools(tmp_path):
    """Unquoted on/off in yaml are booleans: map them, never fall to auto."""
    import textwrap
    for raw, want in (("off", "off"), ("on", "on"), ("auto", "auto")):
        p = tmp_path / f"cfg_{raw}.yaml"
        p.write_text(textwrap.dedent(f"""\
            paths:
              data: {tmp_path}
            telegram:
              enabled: true
              token_env: STICK_TG_TOKEN_TEST
              allowed_users: [1]
            providers:
              - name: p1
                base_url: http://127.0.0.1:1/v1
                api_key_env: K1
                model: m1
            limits:
              worker_process_mode: {raw}
        """))
        cfg = configmod.load(str(p))
        assert cfg.worker_process_mode == want, (raw, cfg.worker_process_mode)


def test_shell_created_file_counts_without_file_done(tmp_path):
    """D910: a file made by shell redirect, never registered with
    file_done, still counts when the brief names a file: no no-file
    retry, the job ends done and the file is delivered."""
    script = {"worker": [
        {"tool_calls": [("shell", {"command": "printf 'ALPHA\\n' > data.csv && ls"})]},
        {"content": "created data.csv with ALPHA in it"}]}
    brief = "save ALPHA to a csv file and send it to me"
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("save alpha csv", brief)

    async def go():
        await app._worker_subprocess(tid, "save alpha csv", brief)
        return await asyncio.wait_for(app.results.get(), 10)

    res = run(go())
    assert res["ok"], res
    assert app.store.task_get(tid)["status"] == "done"
    assert any(f.endswith("data.csv") for f in res["files"]), res
    srv.stop()


def test_a_nonzero_shell_with_files_delivers_them_and_says_so(tmp_path):
    """THE PAIR, half one (main 12-11). A command that exits non-zero and
    still left files: the files are delivered, the task is done, and the
    exit rides as a CAVEAT in the text. The version that called this a
    failure said "no file was produced" while five files were delivered,
    with a sad reaction, and its retry turned 7 model requests into 9.
    Red by removing the files_from_nonzero_shell caveat block."""
    script = {"worker": [
        {"tool_calls": [("shell", {"command":
                                   "printf 'ALPHA\\n' > data.csv && exit 3"})]},
        {"content": "created data.csv with ALPHA in it"}]}
    brief = "save ALPHA to a csv file and send it to me"
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("save alpha csv", brief)

    async def go():
        await app._worker_subprocess(tid, "save alpha csv", brief)
        return await asyncio.wait_for(app.results.get(), 20)

    res = run(go())
    assert res["ok"], res
    assert any(f.endswith("data.csv") for f in res["files"]), res
    assert "exited 3" in res["text"], (
        "the non-zero exit is not carried as a caveat: " + str(res))
    srv.stop()


def test_a_nonzero_shell_with_no_files_says_no_file_and_why(tmp_path):
    """THE PAIR, half two: non-zero and NO file - "no file was produced"
    plus the shell's own exit line. Red by dropping the evidence argument."""
    script = {"worker": [
        {"tool_calls": [("shell", {"command": "exit 3"})]},
        {"content": "created data.csv with ALPHA in it"}]}
    brief = "save ALPHA to a csv file and send it to me"
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("save alpha csv", brief)

    async def go():
        await app._worker_subprocess(tid, "save alpha csv", brief)
        return await asyncio.wait_for(app.results.get(), 20)

    res = run(go())
    assert not res["ok"], res
    assert not res["files"], res
    assert "no file was produced" in res["text"], res
    assert "last shell exit 3" in res["text"], (
        "the no-file failure does not name the exit: " + str(res))
    srv.stop()


def test_a_write_outside_the_workers_scratch_is_refused_before_it_runs(
        tmp_path):
    """THE CONTRACT THIS NOW HOLDS (main 12-12): a worker that writes outside
    its own scratch is refused BEFORE the command runs, and what the user
    reads is that refusal - not "no file was produced" after a command that
    did nothing on his device. It used to run and be reported afterwards; the
    chokepoint made the honest-before-the-fact answer the true one, so this
    test asserts the refusal, that the file genuinely does not exist, and -
    the inverse - that a write inside the worker's own scratch still
    succeeds."""
    script = {"worker": [
        {"tool_calls": [("shell", {"command":
                                   "printf 'ALPHA\\n' > /tmp/elsewhere.csv"})]},
        {"content": "created data.csv with ALPHA in it"}]}
    brief = "save ALPHA to a csv file and send it to me"
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("save alpha csv", brief)

    async def go():
        await app._worker_subprocess(tid, "save alpha csv", brief)
        return await asyncio.wait_for(app.results.get(), 20)

    res = run(go())
    assert not res["ok"], res
    assert "can't touch that" in res["text"], res
    assert "/tmp/elsewhere.csv" in res["text"], res
    assert "no file was produced" not in res["text"], (
        "the refusal is the outcome, not a missing file afterwards: "
        + str(res))
    assert not os.path.exists("/tmp/elsewhere.csv"), (
        "the refused write still landed on disk")
    srv.stop()

    # the inverse: the same write, named inside the worker's own scratch
    script2 = {"worker": [
        {"tool_calls": [("shell", {"command":
                                   "printf 'ALPHA\\n' > inside.csv"})]},
        {"content": "saved inside.csv"}]}
    os.makedirs(str(tmp_path / "second"), exist_ok=True)
    app2, srv2 = _proc_app(tmp_path / "second", script2)
    tid2 = app2.store.task_create("save alpha inside", brief)

    async def go2():
        await app2._worker_subprocess(tid2, "save alpha inside", brief)
        return await asyncio.wait_for(app2.results.get(), 20)

    res2 = run(go2())
    srv2.stop()
    assert "can't touch that" not in str(res2["text"]), res2
    made = [fn for _dp, _dn, fns in os.walk(str(tmp_path / "second"))
            for fn in fns if fn == "inside.csv"]
    assert made, "a write inside the worker's own scratch was refused"


def test_scratch_scan_never_admits_unasked_files(tmp_path):
    """The scratch fallback only runs when the ask names a file: a file
    the worker made on its own initiative for a plain chat question is
    not picked up and delivered (D901 stays fixed)."""
    script = {"worker": [
        {"tool_calls": [("shell", {"command": "printf 'x' > extra.csv"})]},
        {"content": "the answer is 42"}]}
    brief = "what is the answer? tell me in chat"
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("plain question", brief)

    async def go():
        await app._worker_subprocess(tid, "plain question", brief)
        return await asyncio.wait_for(app.results.get(), 10)

    res = run(go())
    assert res["ok"], res
    assert not any(f.endswith("extra.csv") for f in res.get("files") or []), res
    srv.stop()


def test_same_name_jobs_each_deliver_their_own(tmp_path):
    """D911: two jobs asking for the same filename: each delivers its own
    file exactly once - never the other job's, never a null entry."""
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "notes.txt",
                                        "content": "AAA"})]},
        {"tool_calls": [("file_done", {"path": "notes.txt"})]},
        {"content": "notes.txt written with AAA"},
        {"tool_calls": [("write_file", {"path": "notes.txt",
                                        "content": "BBB"})]},
        {"tool_calls": [("file_done", {"path": "notes.txt"})]},
        {"content": "notes.txt written with BBB"}]}
    app, srv = _proc_app(tmp_path, script)
    brief = "write a file notes.txt and send it to me"

    async def one(title):
        tid = app.store.task_create(title, brief)
        await app._worker_subprocess(tid, title, brief)
        res = await asyncio.wait_for(app.results.get(), 10)
        return tid, res

    async def go():
        a = await one("job A")
        b = await one("job B")
        return a, b

    (ta, ra), (tb, rb) = run(go())
    assert ra["ok"] and rb["ok"], (ra, rb)
    for tag, res in (("A", ra), ("B", rb)):
        fs = res.get("files") or []
        assert all(isinstance(f, str) and f for f in fs), (tag, fs)
        assert len(fs) == 1, (tag, fs)
    assert ra["files"][0] != rb["files"][0]
    assert ra["files"][0].endswith(f"w{ta}/notes.txt"), ra["files"]
    assert rb["files"][0].endswith(f"w{tb}/notes.txt"), rb["files"]
    srv.stop()


class _Ctx:
    files = []
    multi = False
    brief_text = ""
    declared_blocked = False


def _forced_ctx(tmp_path, tid, brief, content="ALPHA"):
    f = tmp_path / "out" / f"w{tid}" / "notes.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(content)
    c = _Ctx()
    c.files = [str(f)]
    c.brief_text = brief
    return c


def test_step_cap_with_fulfilled_file_ask_is_done(tmp_path):
    """A step-cap forced final on a simple file ask whose deliverable
    exists non-empty is done, never failed (live 12-09: write_file +
    a refused pdf + a verifying read hit the 3-step cap and a fulfilled
    job reported failed)."""
    script = {"worker": [{"content": "wrote notes.txt with ALPHA in it"}]}
    app, srv = _proc_app(tmp_path, script)
    brief = "write a file notes.txt with ALPHA in it"
    tid = app.store.task_create("save alpha", brief)
    ctx = _forced_ctx(tmp_path, tid, brief)
    status, text = run(app._forced_final([], ctx, "steps", tid,
                                         steps=3, cap=3))
    assert status == "done", (status, text)
    srv.stop()


def test_step_cap_on_research_ask_stays_failed(tmp_path):
    """W1 holds for research: a capped compare/report ask with a draft
    file is still honestly failed, not flipped done."""
    script = {"worker": [{"content": "partial findings so far"}]}
    app, srv = _proc_app(tmp_path, script)
    brief = "research and compare phone prices, write a report file"
    tid = app.store.task_create("research phones", brief)
    ctx = _forced_ctx(tmp_path, tid, brief)
    status, text = run(app._forced_final([], ctx, "steps", tid,
                                         steps=3, cap=3))
    assert status == "failed", (status, text)
    assert "ran out of steps" in text
    srv.stop()


def test_write_file_result_never_carries_a_host_path(tmp_path):
    """D916: the model quotes tool results, so write_file answers with a
    data-root-relative path and the visible layer strips the data dir
    from anything the owner can read."""
    from stick import visible
    script = {"worker": [{"content": "?"}]}
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("t", "b")
    from stick.tools import ToolContext
    ctx = ToolContext(cfg=app.cfg, store=app.store)
    ctx.task_id, ctx.is_worker = tid, True
    from stick import tools as tmod
    out = tmod._write_file({"path": "notes.txt", "content": "X"}, ctx, app)
    assert str(tmp_path) not in out, out
    assert out == f"wrote out/w{tid}/notes.txt", out
    visible.set_data_dir(str(tmp_path))
    assert visible.scrub_ids(
        f"saved to {tmp_path}/out/w{tid}/notes.txt now") == \
        f"saved to out/w{tid}/notes.txt now"
    srv.stop()


def test_failed_job_reason_falls_back_to_last_tool_outcome(tmp_path):
    """D902: a failed job with empty final text reports what its tools
    last said, never a bare 'something broke'."""
    script = {"worker": [{"content": "?"}]}
    app, srv = _proc_app(tmp_path, script)
    tid = app.store.task_create("alloc", "allocate 500 MB and print the size")
    app.store.task_event_add(tid, "tool", "shell", True,
                             "python3 -c ... -> allocation refused")
    app.store.task_event_add(tid, "error", "shell", False,
                             "exit 1 -> MemoryError")
    got = app._task_last_outcome(tid)
    assert "MemoryError" in got, got
    tid2 = app.store.task_create("empty", "nothing ran")
    assert app._task_last_outcome(tid2) == ""
    srv.stop()


def test_config_data_dir_is_absolute(tmp_path):
    """A worker subprocess runs with cwd = the scratch: a relative data
    dir would re-resolve against it and double the scratch (out/w1/w1)."""
    p = tmp_path / "rel.yaml"
    os.environ["STICK_TG_TOKEN_TEST"] = "test"
    p.write_text("paths:\n  data: ./rel_data\n"
                     "telegram:\n  enabled: true\n"
                     "  token_env: STICK_TG_TOKEN_TEST\n"
                     "  allowed_users: [1]\nproviders:\n"
                     "  - name: p1\n    base_url: http://x/v1\n"
                     "    api_key_env: K1\n    model: m1\n")
    os.environ["K1"] = "test"
    cfg = configmod.load(str(p))
    assert os.path.isabs(cfg.data_dir), cfg.data_dir
    out = configmod.dump_for_worker(cfg, str(tmp_path / "w.yaml"))
    cfg2 = configmod.load(out)
    assert os.path.isabs(cfg2.data_dir), cfg2.data_dir


def test_a_front_delegate_runs_the_job_as_its_own_process(tmp_path):
    """THE ONE PATH THE BEHAVIOURAL SUITE NEVER RUNS (12-18).

    558 tests script a worker answer and every one of them goes through
    make_cfg, whose worker_process_mode is "off": the job runs in-process, in
    the test's own memory, and the product's actual execution model - a job
    as its own subprocess, cwd its scratch, a scrubbed env, its own session -
    is only ever exercised by calling _worker_subprocess directly, as the
    tests above do. Nothing proved a front delegate reaches it and comes back
    with the answer, which is what this asserts: the delegate tool call is the
    only way into the worker in production, and the delivery loop is the only
    way out.
    """
    script = {"front": [
        {"tool_calls": [("delegate_task", {
            "title": "say hello",
            "brief": "run echo hello and say what it printed"})]},
        {"content": "on it"}],
        "worker": [
            {"tool_calls": [("shell", {"command": "echo hello"})]},
            # the status line is the worker's own declaration: without it the
            # product reads the answer as PARTIAL and adds "(The worker did
            # not report whether it finished.)", which is correct and is not
            # what this test is about - so the answer declares DONE and the
            # caveat's absence is asserted below
            {"content": "STATUS: DONE\nthe echo said hello"}]}
    app, srv = _proc_app(tmp_path, script, mode="on")
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    app.cfg.ack_delay_s = 0

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "say hello", "message_id": 1})
            for _ in range(600):
                texts = [b for k, b in app.tg.sent if k == "text"]
                if any("echo said hello" in t.lower() for t in texts):
                    return texts
                await asyncio.sleep(0.1)
            raise AssertionError(
                f"no answer through the subprocess worker: {app.tg.sent!r}")
        finally:
            d.cancel()

    texts = run(asyncio.wait_for(go(), 60))
    srv.stop()
    assert any("echo said hello" in t.lower() for t in texts), texts
    assert not any("did not report whether" in t for t in texts), texts


def _alive(pattern):
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True,
                         text=True)
    return [p for p in out.stdout.split() if p.strip()]


def test_a_command_dies_with_the_process_that_ran_it(tmp_path):
    """WHY (main 12-19): bwrap's --die-with-parent took a SIGKILLed worker's
    commands with it; with no bubblewrap the command sat in a session of its
    own and outlived the worker. The shell now sets the parent-death signal
    itself. Driven with sandbox=False so the setsid path is the one measured
    on every box, bwrap or not."""
    import time
    # anchored, so the python -c line that names the command is not a match
    # for it: only a process whose own command line IS the sleep counts
    pattern = "^sleep 31338"
    work = tmp_path / "work"
    work.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import sys, tempfile; sys.path.insert(0, %r)\n"
            "from stick import shellrun\n"
            "f = tempfile.TemporaryFile()\n"
            "shellrun.run('sleep ' + '31338', %r, 600, f, sandbox=False,"
            " data_dir=%r)\n"
            % (backend, str(work), str(data)))
    p = subprocess.Popen([sys.executable, "-c", code])
    try:
        deadline = time.time() + 15
        while time.time() < deadline and not _alive(pattern):
            time.sleep(0.1)
        assert _alive(pattern), "the command never started"
        p.kill()
        p.wait()
        deadline = time.time() + 5
        while time.time() < deadline and _alive(pattern):
            time.sleep(0.1)
        assert not _alive(pattern), "the command outlived its parent"
    finally:
        p.kill()
        subprocess.run(["pkill", "-f", pattern], capture_output=True)


def test_setpriv_keeps_the_parent_death_signal_across_the_drop(monkeypatch):
    """The kernel clears the parent-death signal on a uid change, so on a box
    that drops to the shell user setpriv has to set it again - and an old
    setpriv that does not know the flag is left alone."""
    from stick import shellrun
    drop = ["setpriv", "--reuid=997", "--regid=997", "--clear-groups",
            "--ambient-caps=-all", "--inh-caps=-all", "--", "/bin/sh", "-c",
            "x"]
    monkeypatch.setattr(shellrun, "_PDEATHSIG_FLAG", True)
    got = shellrun._keep_parent_death(list(drop))
    assert got[:2] == ["setpriv", "--pdeathsig=KILL"], got
    assert got[2:] == drop[1:]
    # no uid change, nothing to restore
    plain = ["setpriv", "--ambient-caps=-all", "--inh-caps=-all", "--", "sh"]
    assert shellrun._keep_parent_death(list(plain)) == plain
    monkeypatch.setattr(shellrun, "_PDEATHSIG_FLAG", False)
    assert shellrun._keep_parent_death(list(drop)) == drop
