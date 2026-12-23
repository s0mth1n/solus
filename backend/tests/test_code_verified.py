"""A script he asks for is proven before it is handed over.

Three asks through the real front door, with the real sandbox underneath:
one that works first time, one that fails and then works, and one that never
works. What is asserted each time is what he is told: the verified line with
the exact command, or the honest line saying it was not verified and what
failed.
"""
import os

from stick import codecheck, tools
from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _scripts(app):
    """The script files this run delivered."""
    return [p for k, p in app.tg.sent if k == "doc" and codecheck.is_script(p)]


def _ask(tmp_path, worker_steps, words="write me a script that greets me"):
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "script", "brief": words,
                              "toolsets": ["files", "shell"]})]},
            {"content": "On it."},
        ],
        "worker": worker_steps,
    })
    import asyncio

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": words, "message_id": 1})
            for _ in range(400):
                if any(k == "doc" for k, _ in app.tg.sent):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"nothing was delivered: {app.tg.sent}")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=90))
    srv.stop()
    return app


GOOD = "print('hello from the script')\n"
BROKEN = "print(undefined_name)\n"


def test_a_script_that_works_first_time_is_verified_and_says_its_command(
        tmp_path):
    app = _ask(tmp_path, [
        {"tool_calls": [("write_file", {"path": "greet.py",
                                        "content": GOOD})]},
        {"tool_calls": [("verify_code", {"path": "greet.py"})]},
        {"tool_calls": [("file_done", {"path": "greet.py"})]},
        {"content": "Here is the script."},
    ])
    assert _scripts(app), app.tg.sent
    said = " ".join(_texts(app))
    assert "Verified: it ran in the sandbox, exit 0" in said
    assert "Run it with: python3 greet.py" in said
    assert "Not verified" not in said


def test_a_script_that_fails_then_works_is_fixed_and_re_run(tmp_path):
    app = _ask(tmp_path, [
        {"tool_calls": [("write_file", {"path": "greet.py",
                                        "content": BROKEN})]},
        {"tool_calls": [("verify_code", {"path": "greet.py"})]},
        {"tool_calls": [("write_file", {"path": "greet_fixed.py",
                                        "content": GOOD})]},
        {"tool_calls": [("verify_code", {"path": "greet_fixed.py"})]},
        {"tool_calls": [("file_done", {"path": "greet_fixed.py"})]},
        {"content": "Fixed it and re-ran; here it is."},
    ])
    assert _scripts(app), app.tg.sent
    said = " ".join(_texts(app))
    assert "Verified: it ran in the sandbox, exit 0" in said
    # what was tried is on the record for this run
    trail = [r for r in app.store.audit_list(200)
             if r["action"] == "verify_code"]
    # two attempts were made, and the second one is the one that carried the
    # script out (the line delivered is the Verified one, asserted above)
    assert len(trail) == 2, trail


def test_a_script_that_never_works_is_delivered_with_the_honest_line(
        tmp_path):
    app = _ask(tmp_path, [
        {"tool_calls": [("write_file", {"path": "greet.py",
                                        "content": BROKEN})]},
        {"tool_calls": [("verify_code", {"path": "greet.py"})]},
        {"tool_calls": [("verify_code", {"path": "greet.py"})]},
        {"tool_calls": [("verify_code", {"path": "greet.py"})]},
        {"tool_calls": [("verify_code", {"path": "greet.py"})]},
        {"tool_calls": [("file_done", {"path": "greet.py"})]},
        {"content": "Here it is, but it does not run yet."},
    ])
    assert _scripts(app), app.tg.sent
    said = " ".join(_texts(app))
    assert "Not verified: it failed" in said
    assert "NameError" in said                      # what failed
    assert "Run it with: python3 greet.py" in said
    assert "Verified: it ran" not in said


# ---- the pieces underneath ---------------------------------------------

def test_the_check_runs_on_a_copy_and_never_his_files(tmp_path):
    real = tmp_path / "notes.txt"
    real.write_text("his real notes")
    script = tmp_path / "wrecker.py"
    script.write_text("import os\n"
                      "open('notes.txt', 'w').write('clobbered')\n"
                      "print('ran')\n")
    res = codecheck.run_check(str(script), sandbox=True,
                                data_dir=str(tmp_path))
    assert res["ok"] is True, res
    assert real.read_text() == "his real notes"      # the copy took the write
    assert "ran" in res["stdout"]


def test_a_failure_is_named_not_guessed(tmp_path):
    script = tmp_path / "broken.py"
    script.write_text("raise ValueError('the sample row is missing')\n")
    res = codecheck.run_check(str(script), sandbox=True,
                                data_dir=str(tmp_path))
    assert res["ok"] is False
    assert "the sample row is missing" in res["reason"]
    line = codecheck.verdict(res, attempts=2)
    assert "Not verified" in line and "the sample row is missing" in line
    assert "Run it with:" in line


def test_dependencies_are_named_and_stdlib_is_not(tmp_path):
    assert codecheck.deps_of(
        "import json\nimport os\nfrom requests import get\n",
        "x.py") == ["requests"]
    script = tmp_path / "needs.py"
    script.write_text("import json\nprint(json.dumps({'a': 1}))\n")
    res = codecheck.run_check(str(script), sandbox=True,
                                data_dir=str(tmp_path))
    assert res["ok"] is True
    assert "nothing beyond the standard library" in codecheck.verdict(res)


def test_a_non_script_is_refused_plainly(tmp_path):
    from stick.store import Store
    from types import SimpleNamespace
    cfg = SimpleNamespace(data_dir=str(tmp_path), timezone="UTC",
                          shell_timeout=20, shell_sandbox=True,
                          shell_sandbox_required=False, shell_mem_mb=512,
                          shell_env_pass=(), code_exec_nproc=64)
    ctx = tools.ToolContext(cfg, Store(str(tmp_path)))
    ctx.is_worker = True
    ctx.task_id = 1
    (tmp_path / "report.pdf").write_text("not a script")
    import asyncio
    out = asyncio.run(tools.run_tool("verify_code",
                                     {"path": "report.pdf"}, ctx))
    assert "not a script I can run" in out
