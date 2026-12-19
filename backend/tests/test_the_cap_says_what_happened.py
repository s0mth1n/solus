"""A turn that runs out of steps tells him that, not a status sentence.

The closing turn after the tool loop is the last chance to answer. When it
produces no words of its own, the owner used to hear `_status_fallback()` -
"Nothing is running right now." - which answers a different question and,
on a turn that asked about anything else, answers nothing (parity lane,
12-19, main 973f876a). The line he hears now is about the loop's own end,
and it says what the turn actually ran.
"""

import asyncio

from test_core import make_app, run


def _burn(n, start=1):
    """n front steps that each ask task_status for a task that does not
    exist: no side effect, and no two calls identical (the repeat guard
    would break the loop early, which is its own path)."""
    return [{"tool_calls": [("task_status", {"task_id": i})]}
            for i in range(start, start + n)]


def test_the_cap_says_the_loop_ran_out(tmp_path):
    app, srv = make_app(tmp_path, {"front": _burn(8), "worker": []})
    out = run(asyncio.wait_for(app._front_loop("what is the weather?", False),
                               60))
    srv.stop()
    assert "Nothing is running right now." not in out
    assert "ran out of steps" in out
    # the account names the tool the turn actually kept calling
    assert "task_status" in out


def test_every_call_failed_says_nothing_was_done(tmp_path):
    """convert with units it does not know: eight calls, every one an
    error, so the sentence must say nothing was done rather than list
    them as work."""
    script = [{"tool_calls": [("convert", {"value": i, "from": "zorp",
                                           "to": "blip"})]}
              for i in range(1, 9)]
    app, srv = make_app(tmp_path, {"front": script, "worker": []})
    out = run(asyncio.wait_for(app._front_loop("what is the weather?", False),
                               60))
    srv.stop()
    assert "ran out of steps" in out
    assert "nothing was done" in out
    assert "convert" in out
    assert "Nothing is running right now." not in out


def test_the_cap_names_what_did_run(tmp_path):
    script = [{"tool_calls": [("list_tasks", {})]}] + _burn(7, 2)
    app, srv = make_app(tmp_path, {"front": script, "worker": []})
    out = run(asyncio.wait_for(app._front_loop("what is the weather?", False),
                               60))
    srv.stop()
    assert "ran out of steps" in out
    assert "list_tasks" in out
    assert "Nothing is running right now." not in out


def test_a_status_ask_still_hears_the_state(tmp_path):
    """The one ask the old sentence was written for: he asked what is
    running, so the state is the answer. It is said on top of the cap, not
    instead of it."""
    app, srv = make_app(tmp_path, {"front": _burn(8), "worker": []})
    out = run(asyncio.wait_for(app._front_loop("status?", False), 60))
    srv.stop()
    assert "Nothing is running right now." in out
    assert "ran out of steps" in out


def test_a_repeat_break_says_it_got_stuck(tmp_path):
    """The other door into the same closing turn: the loop stopped because
    the model repeated one call, not because it ran out of steps. The
    sentence must say which."""
    call = {"tool_calls": [("list_tasks", {})]}
    app, srv = make_app(tmp_path, {"front": [call, call, call],
                                   "worker": []})
    out = run(asyncio.wait_for(app._front_loop("what is the weather?", False),
                               60))
    srv.stop()
    assert "stuck" in out
    assert "ran out of steps" not in out
    assert "Nothing is running right now." not in out
