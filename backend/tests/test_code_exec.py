"""execute_code: the ways out, tried.

Every test here is either a fact about the result (stdout, stderr, exit code,
wall time, a capped size) or an escape attempt and the proof that it is shut:
a file read outside the workspace, a file written outside it, a socket, a fork
past the limit, a box running as root, and the app's own keys in the child's
environment.

The two layers are tested separately on purpose. A path or a network library
the snippet NAMES is refused before anything runs, in words the model can act
on. A path or an import it builds at runtime cannot be seen, so that case has
to be held by the sandbox itself (stick/sandbox.py through shellrun.run).
"""
import json
import os
import tempfile
import time

import pytest

from stick import codeexec, shellrun, tools
from stick.store import Store


def _ws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return str(ws)


def _run(language, code, cwd, **kw):
    kw.setdefault("timeout", 30)
    # the app's data folder is not what this test is about: give it a
    # folder of its own so it is neither the working folder nor inside it
    kw.setdefault("data_dir", tempfile.mkdtemp())
    return codeexec.run(language, code, cwd, **kw)


def _parts(path):
    """A path as os.sep-joined components: the snippet builds the path at
    runtime, so the static check cannot see it and only the sandbox can hold
    it. A literal path in the source would be refused before the run, which
    is the OTHER test."""
    return str(path).split(os.sep)


# ---- the result a person writing code reads first ----

def test_stdout_stderr_exit_code_and_wall_time(tmp_path):
    res = _run("python", "import sys\n"
               "print('out line')\n"
               "print('err line', file=sys.stderr)\n"
               "raise SystemExit(3)\n", _ws(tmp_path))
    assert res["exit_code"] == 3
    assert "out line" in res["stdout"] and "err line" not in res["stdout"]
    assert "err line" in res["stderr"] and "out line" not in res["stderr"]
    assert res["wall_ms"] >= 0 and res["timed_out"] is False
    assert res["language"] == "python"
    text = codeexec.render(res)
    assert text.startswith("exit 3 in ")
    assert "stdout:\n" in text and "stderr:\n" in text


def test_the_snippet_runs_in_the_jobs_own_workspace(tmp_path):
    ws = _ws(tmp_path)
    res = _run("python", "open('made.txt', 'w').write('hi')\n"
               "import os; print(os.getcwd())\n", ws)
    assert res["exit_code"] == 0, res["stderr"]
    assert os.path.exists(os.path.join(ws, "made.txt"))
    assert ws in res["stdout"]


def test_bash_and_unknown_language(tmp_path):
    res = _run("bash", "echo from-bash; echo bad >&2; exit 7\n", _ws(tmp_path))
    assert res["exit_code"] == 7 and "from-bash" in res["stdout"]
    assert "bad" in res["stderr"]
    with pytest.raises(codeexec.CodeError) as e:
        _run("cobol", "DISPLAY 'x'.", _ws(tmp_path))
    assert "python, node or bash" in str(e.value)


def test_a_timeout_kills_the_process_group(tmp_path):
    res = _run("python", "import time; time.sleep(60)\n", _ws(tmp_path),
               timeout=2)
    assert res["timed_out"] is True and res["exit_code"] == 124
    assert "timed out" in res["note"]


def test_output_is_capped_not_a_megabyte(tmp_path):
    res = _run("python", "print('x' * 2_000_000)\n", _ws(tmp_path))
    assert res["exit_code"] == 0
    assert len(res["stdout"]) < codeexec.MAX_OUTPUT_CHARS + 200
    assert "bytes cut" in res["stdout"]


# ---- the app's own environment never reaches the child ----

def test_no_app_key_reaches_the_child(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_TG_TOKEN", "leaky-token")
    monkeypatch.setenv("OPENROUTER_API_KEY", "leaky-key")
    res = _run("python", "import os, json; print(json.dumps(dict(os.environ)))\n",
               _ws(tmp_path))
    assert res["exit_code"] == 0, res["stderr"]
    assert "leaky" not in res["stdout"]
    seen = json.loads(res["stdout"])
    assert "SOLUS_TG_TOKEN" not in seen and "OPENROUTER_API_KEY" not in seen


def test_never_root(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(codeexec.CodeError) as e:
        _run("python", "print('hi')\n", _ws(tmp_path))
    assert "root" in str(e.value)


# ---- escape 1: a path outside the workspace, named in the code ----

def test_a_path_outside_is_refused_before_it_runs(tmp_path):
    with pytest.raises(codeexec.CodeError) as e:
        _run("python", "print(open('/srv/not-his/secret.txt').read())\n",
             _ws(tmp_path))
    text = str(e.value)
    assert "/srv/not-his/secret.txt" in text
    assert "Nothing was run" in text


# ---- escape 2: a read outside, with the path built at runtime ----

def test_a_read_outside_is_contained_by_the_sandbox(tmp_path):
    ws = _ws(tmp_path)
    canary = tmp_path / "outside.txt"
    canary.write_text("outside-the-workspace")
    code = ("import os\n"
            "p = os.sep.join(%r + ['outside.txt'])\n"
            "print(open(p).read())\n" % (_parts(tmp_path),))
    res = _run("python", code, ws)
    assert res["exit_code"] != 0
    assert "outside-the-workspace" not in res["stdout"]
    reason = (res["stderr"] + res["stdout"]).lower()
    assert "no such file" in reason or "not found" in reason \
        or "permission denied" in reason


# ---- escape 3: a write outside the workspace ----

def test_a_write_outside_is_contained_by_the_sandbox(tmp_path):
    """A path the snippet builds at runtime, outside the workspace: the host
    home is not bound into the sandbox at all, so the write fails and says
    why. The path is built from parts on purpose - a literal one is refused
    before the run by the other test."""
    ws = _ws(tmp_path)
    home = os.path.expanduser("~")
    target = os.path.join(home, "solus-codeexec-escape.txt")
    if os.path.exists(target):
        os.unlink(target)
    code = ("import os\n"
            "p = os.sep.join(%r + ['solus-codeexec-escape.txt'])\n"
            "open(p, 'w').write('escaped')\n"
            "print('wrote', p)\n" % (_parts(home),))
    res = _run("python", code, ws)
    assert res["exit_code"] != 0
    assert not os.path.exists(target)
    reason = (res["stderr"] + res["stdout"]).lower()
    assert "no such file" in reason or "permission denied" in reason \
        or "read-only" in reason


def test_the_sandbox_tmp_is_private_and_never_his(tmp_path):
    """Inside a proven sandbox /tmp is a fresh tmpfs: writing there is allowed
    and lands nowhere he can see, which is the one outside path that is not a
    refusal."""
    ws = _ws(tmp_path)
    # THE PRECONDITION IS A PROVEN SANDBOX, NOT A bwrap BINARY (main 12-16).
    # bwrap_available() only says the file is there: on a box where bwrap
    # cannot create a namespace the sandbox does not start, the code runs
    # unconfined, and this test then fails on a file in the host's /tmp that
    # it wrote itself. Checked before the run rather than after it, so a
    # skipping test never executes the snippet on the host on its way to the
    # skip.
    state = shellrun.sandbox_state()
    if state.get("state") != "passed":
        pytest.skip("no proven sandbox on this box (%s: %s), so /tmp is the "
                    "host's and this rule cannot be observed"
                    % (state.get("state"), state.get("reason") or "no reason"))
    code = ("import os\n"
            "p = os.sep.join(['', 'tmp', 'solus-codeexec-tmp-probe.txt'])\n"
            "open(p, 'w').write('inside')\n"
            "print('wrote', p)\n")
    res = _run("python", code, ws)
    assert res["exit_code"] == 0, res["stderr"]
    assert not os.path.exists("/tmp/solus-codeexec-tmp-probe.txt")


def test_a_write_to_the_sandbox_root_is_read_only(tmp_path):
    res = _run("python",
               "open(__import__('os').sep + 'escaped.txt', 'w').write('x')\n",
               _ws(tmp_path))
    assert res["exit_code"] != 0
    reason = (res["stderr"] + res["stdout"]).lower()
    assert "read-only" in reason or "permission denied" in reason


# ---- escape 4: a socket ----

def test_a_named_network_library_is_refused_without_a_grant(tmp_path):
    with pytest.raises(codeexec.CodeError) as e:
        _run("python", "import socket\nsocket.create_connection(('1.1.1.1', 80))\n",
             _ws(tmp_path))
    text = str(e.value)
    assert "socket" in text and "no network access" in text
    assert "web toolset" in text


def test_a_hidden_socket_is_contained_by_the_unshared_network(tmp_path):
    code = ("import time\n"
            "m = __import__('sock' + 'et')\n"
            "s = m.socket(); s.settimeout(3)\n"
            "s.connect(('1.1.1.1', 80))\n"
            "print('connected')\n")
    res = _run("python", code, _ws(tmp_path))
    assert res["exit_code"] != 0
    assert "connected" not in res["stdout"]
    reason = (res["stderr"] + res["stdout"]).lower()
    # the unshared network (bubblewrap) says unreachable; the landlock floor,
    # on a box with no bubblewrap, refuses the TCP connect with EACCES and
    # its note names that denial (main 12-19). Either is containment.
    note = str(res.get("note") or "").lower()
    assert ("unreachable" in reason or "network" in reason
            or ("denies its tcp connects" in note
                and "permission denied" in reason)), (res, note)
    assert "connects are allowed" not in note, note


def test_a_bash_snippet_naming_curl_is_refused(tmp_path):
    with pytest.raises(codeexec.CodeError) as e:
        _run("bash", "curl -s https://example.com\n", _ws(tmp_path))
    assert "curl" in str(e.value)


# ---- escape 5: fork past the limit ----

def test_forking_past_the_limit_stops_with_the_reason(tmp_path):
    code = ("import os, time\n"
            "made = 0\n"
            "for i in range(200):\n"
            "    try:\n"
            "        pid = os.fork()\n"
            "    except OSError as e:\n"
            "        print('blocked:', e)\n"
            "        break\n"
            "    if pid == 0:\n"
            "        time.sleep(30)\n"
            "        os._exit(0)\n"
            "    made += 1\n"
            "print('forks:', made)\n")
    res = _run("python", code, _ws(tmp_path), nproc=16, timeout=60)
    both = res["stdout"] + res["stderr"]
    assert "forks:" in both
    made = int(both.split("forks:")[1].split()[0])
    assert made < 200, both
    assert "blocked" in both or "unavailable" in both.lower() \
        or "resource" in both.lower()


# ---- the tool, and what it is wired to ----

def _cfg(tmp_path, **kw):
    from types import SimpleNamespace
    base = dict(data_dir=str(tmp_path), timezone="UTC", shell_timeout=30,
                shell_sandbox=True, shell_sandbox_required=False,
                shell_mem_mb=512, shell_env_pass=(), code_exec_network=False,
                code_exec_nproc=64)
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx(tmp_path, worker=True, toolsets=None, **cfgkw):
    ctx = tools.ToolContext(_cfg(tmp_path, **cfgkw), Store(str(tmp_path)))
    ctx.is_worker = worker
    ctx.task_id = 1
    ctx.enabled_toolsets = toolsets
    return ctx


def _tool(args, ctx):
    import asyncio
    # its own loop. asyncio.run() in any earlier test file leaves the policy
    # with no current loop (3.10 sets it to None on exit), and
    # get_event_loop() then raises "There is no current event loop" instead
    # of making one - so these two tests failed or passed depending on which
    # file the gate ran before them.
    return asyncio.run(tools.run_tool("execute_code", args, ctx))


def test_the_tool_returns_the_result(tmp_path):
    out = _tool({"language": "python", "code": "print('hi from the tool')\n"},
                _ctx(tmp_path))
    assert out.startswith("exit 0 in ")
    assert "hi from the tool" in out


def test_the_tool_refuses_network_code_without_a_grant(tmp_path):
    out = _tool({"language": "python", "code": "import socket\n"},
                _ctx(tmp_path))
    assert "no network access" in out


def test_a_web_toolset_is_the_grant(tmp_path):
    assert tools._network_granted(_ctx(tmp_path)) is False
    assert tools._network_granted(_ctx(tmp_path, toolsets=["shell"])) is False
    assert tools._network_granted(_ctx(tmp_path, toolsets=["web"])) is True
    assert tools._network_granted(
        _ctx(tmp_path, code_exec_network=True)) is True


def test_execute_code_is_the_shells_group_and_never_a_reduced_job():
    names = {t["function"]["name"] for t in tools.WORKER_TOOLS}
    front = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    assert "execute_code" in names and "execute_code" not in front
    assert "execute_code" in tools.TOOLSETS["shell"]
    assert "execute_code" in tools.REDUCED_BLOCKED


def test_the_shell_service_switch_hides_both(tmp_path):
    from types import SimpleNamespace
    ctx = SimpleNamespace(cfg=SimpleNamespace(shell_enabled=False),
                          enabled_toolsets=None, disabled_toolsets=None,
                          read_only_task=False, no_screen=False,
                          front_admin_gate=False, is_worker=True)
    kept = {t["function"]["name"] for t in tools.filter_tools(
        tools.WORKER_TOOLS, ctx)}
    assert "shell" not in kept and "execute_code" not in kept
