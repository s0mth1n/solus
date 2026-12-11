"""Plan tracking and repeat detection (solus/plan.py)."""

import pytest

from solus.plan import Plan, RepeatGuard


def test_plan_walks_steps():
    p = Plan("brief on rival pricing", ["gather", "compare", "write"])
    assert p.current == 0 and not p.done()
    assert p.advance() == 1
    assert p.steps[0]["status"] == Plan.DONE
    p.mark(1, Plan.FAILED)
    assert p.current == 2
    p.advance()
    assert p.done() and p.current == 3


def test_plan_render_marks():
    p = Plan("g", ["a", "b", "c"])
    p.advance()
    p.mark(1, Plan.SKIPPED)
    text = p.render()
    assert "1. [x] a" in text and "2. [-] b" in text and "3. [ ] c" in text
    assert text.startswith("Plan: g")


def test_plan_bad_status_rejected():
    p = Plan("g", ["a"])
    with pytest.raises(ValueError):
        p.mark(0, "maybe")
    with pytest.raises(IndexError):
        p.mark(3, Plan.DONE)


def test_repeat_guard_flags_identical_calls():
    g = RepeatGuard()
    assert g.check("shell", '{"cmd": "ls"}') is False
    assert g.check("shell", '{"cmd": "ls"}') is True
    # different args are a different call
    assert g.check("shell", '{"cmd": "pwd"}') is False


def test_browser_read_after_page_change_is_not_a_repeat():
    g = RepeatGuard()
    assert g.check("browser_state", "{}") is False
    assert g.check("browser_click", '{"id": 2}') is False
    g.page_action("browser_click", True)                    # click worked
    assert g.check("browser_state", "{}") is False          # new page, new read
    assert g.check("browser_state", "{}") is True           # same page: repeat
    # a successful mutation re-keys against the new page
    assert g.check("browser_click", '{"id": 2}') is False


def test_identical_failing_browser_action_still_caught():
    # reviewer B3: a FAILED page action must not bump the epoch, so the
    # Nth identical failing click is still flagged as a repeat
    g2 = RepeatGuard()
    assert g2.check("browser_click", '{"id": 9}') is False
    g2.page_action("browser_click", False)                  # failed: no bump
    assert g2.check("browser_click", '{"id": 9}') is True   # caught
    g2.page_action("browser_click", False)
    assert g2.check("browser_click", '{"id": 9}') is True
    # a read never bumps the epoch either
    g2.page_action("browser_state", True)
    assert g2.page_epoch == 0


# ---- worker plan integration (plan note, plan_update tool) ----

import asyncio
import json

from solus.agent import Solus, _plan_note
from solus.plan import Plan as _P


def test_plan_note_only_for_multi_step():
    assert _plan_note("ping", "hi") == ""
    note = _plan_note("price brief", "Compare rival phone prices in India "
                      "and write a short brief with a recommendation and a "
                      "table covering every storage variant of each model.")
    assert "plan_update" in note


def _app_ctx(tmp_path):
    from solus import tools as _tools
    from solus.config import Config, Provider
    from solus.store import Store

    cfg = Config(telegram_token_env="X", allowed_users=[1],
                 providers=[Provider(name="p", base_url="http://x",
                                     api_key_env="K_PLAN", model="m")],
                 data_dir=str(tmp_path))
    app = Solus.__new__(Solus)
    app.cfg = cfg
    ctx = _tools.ToolContext(cfg, Store(str(tmp_path)))
    app.store = ctx.store
    return app, ctx


def test_plan_update_declares_and_ticks(tmp_path):
    app, ctx = _app_ctx(tmp_path)

    def call(args):
        return asyncio.run(app._worker_tool_inner(
            {"function": {"name": "plan_update",
                          "arguments": json.dumps(args)}}, ctx, 1))

    out = call({"steps": ["gather prices", "compare", "write brief"]})
    assert "1. [ ] gather prices" in out and ctx.plan is not None
    ctx.actions_since_plan = 1          # a tool ran since the plan was set
    out = call({"done": [1, 2]})
    assert "1. [x] gather prices" in out and "3. [ ] write brief" in out
    assert ctx.plan.current == 2
    ctx.actions_since_plan = 1
    assert call({"done": [9]}).startswith("error")
    # one declared step is not a plan
    app2, ctx2 = _app_ctx(tmp_path / "b")
    out2 = asyncio.run(app2._worker_tool_inner(
        {"function": {"name": "plan_update",
                      "arguments": json.dumps({"steps": ["just one"]})}},
        ctx2, 1))
    assert out2 == "no plan for this task"
    # ticking with no plan declared says so instead of crashing
    app3, ctx3 = _app_ctx(tmp_path / "c")
    ctx3.actions_since_plan = 1
    out3 = asyncio.run(app3._worker_tool_inner(
        {"function": {"name": "plan_update",
                      "arguments": json.dumps({"done": [1]})}}, ctx3, 1))
    assert out3 == "no plan for this task"


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K_PLAN']:
        monkeypatch.setenv(_v, "test-key")
