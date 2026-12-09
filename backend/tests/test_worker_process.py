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
