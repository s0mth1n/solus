"""A worker that dies leaves a record, and the ceiling only bites where the
platform can hold it (issue #300).

On the A34 every background job died six milliseconds after spawn, and the
only evidence in existence was "its process died mid-run":

  {"event": "worker_proc_start", "id": 3, "pid": 9284}      1797786429.8397
  {"event": "stopped_worker_spoke", "id": 3, "why": "its process died mid-run"}

Three things were wrong, and these pin each of them. The child's stderr went
to a pipe nobody read until it had already exited, so a death before the
first write left nothing; the exit status was never logged, so a signal, an
exit code and a failed exec all read the same; and worker_mem_mb became
RLIMIT_AS, which caps ADDRESS SPACE - bionic CPython reserves more than a
gigabyte of it before it runs a line, so a 384 MB cap aborted the child
before main(). The cap was never a ceiling on the phone, it was a reason no
worker existed.

So: the cap is measured against the child it is imposed on, the resident
ceiling is enforced by the worker itself, and a death says which status,
which signal and what the child last said.
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_core import MockLLMServer, FakeTG, run  # noqa: E402

from stick import agent as A  # noqa: E402
from stick import config as configmod  # noqa: E402
from stick import workerd  # noqa: E402
from stick.agent import Stick  # noqa: E402
from stick.llm import LLM  # noqa: E402
from stick.store import Store  # noqa: E402


def _app(tmp_path, script, mem_mb=384, mode="on"):
    """A Stick whose config really comes from a yaml file, so the worker
    subprocess reloads the same chain (the mock's URL included)."""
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
        "  worker_timeout: 60",
        f"  worker_process_mode: {mode}",
        f"  worker_mem_mb: {mem_mb}",
    ]) + "\n")
    os.environ["K1"] = "test"
    os.environ["STICK_TG_TOKEN_TEST"] = "test"
    cfg = configmod.load(str(cfg_path))
    cfg.require_search = False
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    return app, srv


def _events(app, name):
    """Every trace event of one name, oldest first."""
    import json
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("event") == name:
                    out.append(ev)
    except OSError:
        pass
    return out


def _row(app, tid):
    return app.store.db.execute(
        "SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()


def _child_path():
    return A._child_pythonpath(
        sys.path, os.path.dirname(os.path.abspath(A.__file__)))


# ---- the cap is measured against the child it is imposed on ---------------

def test_a_cap_the_interpreter_cannot_start_under_is_not_applied():
    """The phone, as a number: 1200 MB of address space reserved at startup
    and a 384 MB ceiling. The old code set it anyway and the child aborted
    in six milliseconds; the guard refuses, and says why in words a reader
    can act on."""
    cap, why = A.worker_as_cap_mb(384, 1200)
    assert cap == 0
    assert "384" in why and "1200" in why
    assert "stop the worker instead of bounding it" in why


def test_a_cap_with_room_is_applied():
    """The VPS case, and this box: the ceiling is real and it costs nothing,
    so it stays."""
    cap, why = A.worker_as_cap_mb(384, 51)
    assert cap == 384
    assert why == ""


def test_an_unmeasurable_child_gets_no_address_space_cap_and_no_pretence():
    """0 from the measurement is "not known", never "no ceiling": the guard
    refuses the cap and the resident ceiling carries on."""
    cap, why = A.worker_as_cap_mb(384, 0)
    assert cap == 0
    assert "could not be measured" in why


def test_a_cap_below_the_baseline_really_kills_the_child(tmp_path):
    """The mechanism, on this box, so the guard is not superstition. The
    shape varies with how far the child got before the allocation failed -
    SIGSEGV at 3 MB here, SIGABRT at 10 MB, a loader error at 8 - which is
    exactly why the parent logs the signal rather than guessing a cause."""
    base = A.child_vmsize_mb({"PYTHONPATH": _child_path()})
    if base <= 0:
        import pytest
        pytest.skip("address space cannot be measured on this box")
    cap = max(2, base // 10)

    def pre():
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (cap * 1024 * 1024,) * 2)

    out = subprocess.run([sys.executable, "-c", "print('alive')"],
                         capture_output=True, text=True, preexec_fn=pre,
                         timeout=60)
    assert out.returncode != 0, (cap, out.stdout)
    assert out.stdout.strip() == ""
    why = A.worker_death_reason(out.returncode, out.stderr, 0.004, cap)
    assert "before it started" in why
    assert ("killed by SIG" in why) or ("exited with status" in why), why


# ---- the sentence names the cause ----------------------------------------

def test_the_sentence_names_the_signal_and_the_cap_that_did_it():
    why = A.worker_death_reason(-6, "", 0.006, 384)
    assert "SIGABRT" in why
    assert "before it started" in why
    assert "384 MB address-space cap" in why
    assert "died mid-run" not in why


def test_the_sentence_names_the_status_and_the_last_thing_it_said():
    err = ("Traceback (most recent call last):\n"
           "  File \"<frozen runpy>\", line 198, in _run_module_as_main\n"
           "ModuleNotFoundError: No module named 'snowballstemmer'\n")
    why = A.worker_death_reason(1, err, 3.0)
    assert "exited with status 1" in why
    assert "mid-run" in why
    assert "No module named 'snowballstemmer'" in why
    # the traceback is not the answer: the last line is
    assert "Traceback" not in why


def test_a_line_cut_in_half_by_the_kill_is_not_quoted():
    """A worker killed mid-write leaves half a line. Quoting it reads as
    corruption in the owner's sentence, so a partial last line is dropped."""
    assert A.last_words("complete line\nhalf a li") == "complete line"
    assert A.last_words("only half") == ""
    assert A.last_words("") == ""


# ---- a real death leaves a real record -----------------------------------

def test_a_worker_that_dies_at_spawn_leaves_a_log_and_says_why(tmp_path,
                                                              monkeypatch):
    """The negative of the old behaviour: break the child's import path so it
    dies before it runs, and watch the death become legible. Remove the log
    or the returncode and this goes back to "its process died mid-run"."""
    app, srv = _app(tmp_path, {"worker": [{"content": "never reached"}]})
    tid = app.store.task_create("say hello", "run echo hello")
    # the child cannot import the package: a real spawn failure, exit 1
    monkeypatch.setattr(A, "_child_pythonpath",
                        lambda p, d: "/nonexistent-pkg-root")

    async def go():
        await app._worker_subprocess(tid, "say hello", "run echo hello")

    try:
        run(go())
    finally:
        srv.stop()
    status, result = _row(app, tid)
    assert status == "failed"
    assert "exited with status 1" in result, result
    assert "No module named" in result, result
    assert "its process died mid-run" not in result
    # and the child's own words are on disk, from spawn
    log = tmp_path / "worker-logs" / f"task-{tid}.log"
    assert log.exists(), os.listdir(tmp_path)
    assert "No module named" in log.read_text()
    died = _events(app, "worker_proc_ended")
    assert died and died[-1]["rc"] == 1, died
    assert died[-1]["log"] == str(log)
    assert died[-1]["secs"] < 30


def test_a_worker_over_its_resident_ceiling_says_so_before_it_dies(tmp_path):
    """The ceiling that works where RLIMIT_AS cannot. A 1 MB ceiling cannot
    be an address-space cap (the guard refuses it) but it is a real resident
    ceiling: the worker measures its own RSS, writes the line, and dies. The
    line is in the log and in the sentence to the owner."""
    # a job that lives long enough to be sampled: the watch looks every
    # 500 ms, so a job that finishes inside that is never over its ceiling
    # for longer than nobody is watching
    app, srv = _app(tmp_path, {"worker": [
        {"tool_calls": [("shell", {"command": "sleep 3"})]},
        {"content": "never reached"}]}, mem_mb=1)
    tid = app.store.task_create("say hello", "sleep for a while")

    async def go():
        await app._worker_subprocess(tid, "say hello", "sleep for a while")

    try:
        run(go())
    finally:
        srv.stop()
    status, result = _row(app, tid)
    assert status == "failed"
    assert "memory ceiling" in result, result
    assert "SIGKILL" in result, result
    log = (tmp_path / "worker-logs" / f"task-{tid}.log").read_text()
    assert "over the 1 MB ceiling" in log, log[-400:]
    # the address-space cap was refused, and the trace says so
    ceiling = _events(app, "worker_mem_ceiling")
    assert ceiling and ceiling[-1]["mode"] == "resident"
    assert ceiling[-1]["as_mb"] == 0
    assert "under the" in ceiling[-1]["why"]


def test_a_worker_still_runs_where_no_address_space_cap_is_available(
        tmp_path, monkeypatch):
    """The phone after the fix: the platform cannot hold an AS cap, so none
    is applied - and a delegated job still finishes and reports."""
    app, srv = _app(tmp_path, {"worker": [
        {"tool_calls": [("shell", {"command": "echo hello"})]},
        {"content": "the echo said hello"}]})
    tid = app.store.task_create("say hello", "run echo hello and say it")

    async def huge(env):
        return 100_000          # an interpreter that reserves 100 GB

    monkeypatch.setattr(A, "_child_vmsize_mb", huge)

    async def go():
        import asyncio
        await app._worker_subprocess(tid, "say hello",
                                     "run echo hello and say it")
        return await asyncio.wait_for(app.results.get(), 20)

    try:
        res = run(go())
    finally:
        srv.stop()
    assert res["ok"], res
    assert "hello" in res["text"]
    assert app.store.task_get(tid)["status"] == "done"
    ceiling = _events(app, "worker_mem_ceiling")
    assert ceiling and ceiling[-1]["mode"] == "resident"
    assert ceiling[-1]["mb"] == 384


# ---- the watch itself ----------------------------------------------------

def test_the_ceiling_line_is_silent_under_the_ceiling():
    assert workerd.memory_ceiling_line(384, 300) == ""
    assert workerd.memory_ceiling_line(0, 9999) == ""
    line = workerd.memory_ceiling_line(384, 500)
    assert "500 MB" in line and "384 MB" in line


def test_the_watch_dies_over_the_ceiling_and_says_why():
    seen = []
    t = workerd.start_memory_watch(10, interval=0.01, rss=lambda: 99,
                                   die=seen.append)
    t.join(5)
    assert not t.is_alive()
    assert seen and "99 MB" in seen[0] and "10 MB" in seen[0]


def test_the_watch_leaves_a_worker_under_its_ceiling_alone():
    calls = []
    t = workerd.start_memory_watch(384, interval=0.01, rss=lambda: 100,
                                   die=calls.append)
    time.sleep(0.1)
    assert t.is_alive() and not calls


def test_the_configured_ceiling_reaches_the_child(tmp_path):
    """#300's second question. worker_mem_mb=16384 on the phone did not revive
    the worker, and nothing on the box could say whether the number had
    reached the spawn at all. The child now reports its own limits first, in
    the kernel's numbers, so the answer is in the log rather than in an
    argument about which file was edited."""
    app, srv = _app(tmp_path, {"worker": [
        {"tool_calls": [("shell", {"command": "echo hello"})]},
        {"content": "the echo said hello"}]}, mem_mb=16384)
    tid = app.store.task_create("say hello", "run echo hello")

    async def go():
        import asyncio
        await app._worker_subprocess(tid, "say hello", "run echo hello")
        return await asyncio.wait_for(app.results.get(), 20)

    try:
        res = run(go())
    finally:
        srv.stop()
    assert res["ok"], res
    got = _events(app, "worker_proc_limits")
    assert got, "the child never said what it got"
    assert got[-1]["as_mb"] == 16384, got[-1]
    assert got[-1]["cpu_s"] == 86400, got[-1]
    assert got[-1]["as_hard_mb"] in (-1, 16384) or got[-1]["as_hard_mb"] >= 16384


def test_a_budget_too_small_for_the_interpreter_never_reaches_the_child(tmp_path):
    """The wiring, not only the decision: 32 MB is under what this
    interpreter needs, so the child must start with NO address-space cap.
    This is the phone's shape on a box that can run it: before the guard the
    same config capped the child and it never started.

    32 MB of RESIDENT memory is far too little for a Python worker (the
    import alone is over 100 MB), so the resident watch stops it - which is
    the other half working. That is why this reads the child's own report and
    the ceiling the parent chose, not the task's result."""
    app, srv = _app(tmp_path, {"worker": [
        {"tool_calls": [("shell", {"command": "echo hello"})]},
        {"content": "the echo said hello"}]}, mem_mb=32)
    tid = app.store.task_create("say hello", "run echo hello")

    async def go():
        # the child has ended when this returns (worker_proc_ended is traced
        # inside it). The test used to wait 20 s more for a result on the
        # queue that it never read; the resident watch kills this child on
        # purpose, and whether a result was queued before the kill depends on
        # timing, so on a loaded runner the wait timed out (12-23).
        await app._worker_subprocess(tid, "say hello", "run echo hello")

    try:
        run(go())
    finally:
        srv.stop()
    assert _events(app, "worker_proc_ended"), "the child never ended"
    got = _events(app, "worker_proc_limits")
    assert got and got[-1]["as_mb"] == -1, got[-1:]
    ceiling = _events(app, "worker_mem_ceiling")
    assert ceiling and ceiling[-1]["mode"] == "resident"
    assert ceiling[-1]["as_mb"] == 0 and ceiling[-1]["mb"] == 32
    assert "under the" in ceiling[-1]["why"], ceiling[-1]


def test_the_doctor_says_which_ceilings_this_box_really_has(tmp_path):
    """A man reading config should not have to know his interpreter's virtual
    size (main 12-20). The doctor names the ceiling that is really there, so
    a limit that cannot be applied is never left looking applied."""
    from stick import doctor
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.worker_mem_mb = 384
        by = {c["id"]: c for c in doctor.doctor(app)["checks"]}
        assert "worker_mem" in by, sorted(by)
        cap, _why = A.worker_as_cap_mb(
            384, A.child_vmsize_mb({"PYTHONPATH": _child_path()}))
        if cap:
            assert by["worker_mem"]["level"] == "ok", by["worker_mem"]
            assert "address space" in by["worker_mem"]["message"]
        else:
            assert by["worker_mem"]["level"] == "warn", by["worker_mem"]
            assert "resident" in by["worker_mem"]["message"]

        app.cfg.worker_mem_mb = 32
        by = {c["id"]: c for c in doctor.doctor(app)["checks"]}
        assert by["worker_mem"]["level"] == "warn", by["worker_mem"]
        assert "resident memory" in by["worker_mem"]["message"]
        assert "address-space cap is applied here" in by["worker_mem"]["message"]
    finally:
        srv.stop()


def test_a_worker_that_writes_to_stderr_has_it_in_the_log(tmp_path,
                                                          monkeypatch):
    """The redirect is real, on a clean exit too (main 12-20).

    The phone's task-8 and task-9 logs were both 0 bytes and that was read as
    a lost redirect. It is not one: a healthy worker writes JSON on stdout and
    nothing on stderr, so an empty log is the correct result. This proves the
    file IS the child's stderr by making a child say something on it and
    reading the file back - and it exits 0, so the same run shows the event
    saying clean.
    """
    shim = tmp_path / "siteshim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import sys\n"
        "sys.stderr.write('worker says hello on stderr\\n')\n"
        "sys.stderr.flush()\n")
    app, srv = _app(tmp_path, {"worker": [{"content": "it ran and said so"}]})
    tid = app.store.task_create("say hello", "run echo hello")
    # the shim rides in front of the real path, so the worker still imports
    # (read the real path BEFORE patching the function that builds it)
    real = _child_path()
    monkeypatch.setattr(A, "_child_pythonpath",
                        lambda p, d: str(shim) + os.pathsep + real)

    async def go():
        await app._worker_subprocess(tid, "say hello", "run echo hello")

    try:
        run(go())
    finally:
        srv.stop()
    log = (tmp_path / "worker-logs" / f"task-{tid}.log").read_text()
    assert "worker says hello on stderr" in log, log[-400:]
    ended = _events(app, "worker_proc_ended")
    assert ended, "no worker_proc_ended event"
    assert ended[-1]["rc"] == 0 and ended[-1]["clean"] is True, ended[-1]
    assert ended[-1]["tail"] == "worker says hello on stderr", ended[-1]


def test_the_address_space_cap_leaves_room_for_threads_and_tools(tmp_path):
    """#321 review (12-21). Capped at worker_mem_mb, a 4-core glibc box ran
    out of address space at 98 MB resident: the PDF renderer failed with
    MemoryError and the next tool with "can't start new thread", because the
    startup measurement sees one thread and no renderer. The kernel cap is a
    backstop a gigabyte above what the interpreter needs; the resident watch
    is the ceiling. A worker under the default config must start threads and
    write a file."""
    base = A.child_vmsize_mb({"PYTHONPATH": _child_path()})
    if base <= 0:
        import pytest
        pytest.skip("address space cannot be measured on this box")
    app, srv = _app(tmp_path, {"worker": [
        {"tool_calls": [("shell", {"command": "echo hello"})]},
        {"content": "the echo said hello"}]}, mem_mb=384)
    tid = app.store.task_create("say hello", "run echo hello")

    async def go():
        import asyncio
        await app._worker_subprocess(tid, "say hello", "run echo hello")
        return await asyncio.wait_for(app.results.get(), 20)

    try:
        res = run(go())
    finally:
        srv.stop()
    ceiling = _events(app, "worker_mem_ceiling")
    assert ceiling and ceiling[-1]["mode"] == "address-space+resident"
    assert ceiling[-1]["as_mb"] >= base + 1024, ceiling[-1]
    assert ceiling[-1]["mb"] == 384
    assert res["ok"], res
    assert "can't start new thread" not in str(res)
