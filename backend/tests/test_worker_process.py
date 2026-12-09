"""limits.worker_process_mode: a job runs as its own subprocess - cwd its
scratch, a scrubbed env, its own session; a timeout kills the whole
process group. auto enables it from ~1.5 GB RAM (never on the Nano)."""
import asyncio
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_core import MockLLMServer, FakeTG, run  # noqa: E402

from solus import config as configmod  # noqa: E402
from solus.agent import Solus  # noqa: E402
from solus.llm import LLM  # noqa: E402
from solus.store import Store  # noqa: E402


def _proc_app(tmp_path, script, mode="on"):
    """A Solus whose config really comes from a yaml file, so the worker
    subprocess reloads the exact same chain (the mock's URL included)."""
    srv = MockLLMServer(script)
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("\n".join([
        "paths:",
        f"  data: {tmp_path}",
        "telegram:",
        "  enabled: true",
        "  token_env: SOLUS_TG_TOKEN_TEST",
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
    os.environ["SOLUS_TG_TOKEN_TEST"] = "test"
    cfg = configmod.load(str(cfg_path))
    cfg.require_search = False
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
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
        run(go())
        raised = False
    except (TimeoutError, asyncio.TimeoutError):
        raised = True
    assert raised
    # no orphaned child or grandchild: the pgroup kill got the sleep too
    out = subprocess.run(["pgrep", "-f", "sleep 31337"],
                         capture_output=True, text=True)
    alive = [p for p in out.stdout.split()
             if p.strip() and int(p) != os.getpid()]
    assert not alive, f"stray processes: {alive}"
    srv.stop()


def test_worker_process_mode_auto_derivation(tmp_path, monkeypatch):
    app, srv = _proc_app(tmp_path, {"worker": []}, mode="auto")
    import solus.agent as agent_mod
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
              token_env: SOLUS_TG_TOKEN_TEST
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
