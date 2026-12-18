"""The prompt tells the model the shell is off AND how to turn it on.

live 12-18: "Run this in the background: sleep 300" on a box whose shell was
off. The offered list carried use_toolsets and no shell tool; the model called
nothing and improvised "I did not keep what you told me about ...". Told by
name to use start_command it still called nothing, because nothing had told it
the capability was switched off or that switching it on was a thing it could
do. Turn three, where it worked, is the same model doing exactly that:
tool_search found start_command [shell], use_toolsets enabled the shell, and
the next turn called it.

So the fix is a line in the registry the prompt is built from, not a branch
for each phrasing. These tests pin the line and pin that the path it names
works: enabling the group puts the launcher in reach and it starts a job.
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from solus import bgjob, prompts, tools  # noqa: E402
from test_core import make_app, run  # noqa: E402

# THE LINE CHANGED ON 12-18 (5909fa67, and 2a36de10 rewrote around it): it used
# to name "enable the shell group with use_toolsets" as the way back, and that
# move cannot work from the front - the front's schema comes from a fixed list
# of 52 names rather than from the groups, so enabling the group cannot put a
# shell tool into a list it was never drawn from. The way back that does work is
# delegate_task, so that is what the line names now. These constants follow the
# line; the test below still pins that enabling the group puts the launcher in
# reach for a caller that CAN see it, which is the half that was ever true.
LINE_OFF = "a command or a background-job ask cannot run"
LINE_ON = "A command or background-job ask is a delegate_task"


def _cfg(shell_on: bool):
    return SimpleNamespace(shell_enabled=shell_on, browser_enabled=False,
                           phone_enabled=False, mail_enabled=False,
                           calendar_enabled=False, timezone="Asia/Calcutta",
                           data_dir="/tmp/x")


def test_the_block_says_the_shell_is_off_and_the_way_back():
    off = prompts.capabilities(_cfg(False))
    assert LINE_OFF in off, [l for l in off.splitlines() if "Shell" in l]
    assert "use_toolsets" in off
    on = prompts.capabilities(_cfg(True))
    assert LINE_ON in on
    # the off-sentence itself, not the phrase both lines share
    assert "Shell is off" not in on
    # and it no longer promises the move that cannot work from the front
    assert "enable the shell group with use_toolsets" not in off


def test_the_on_line_names_the_way_back_when_the_group_is_off(tmp_path):
    """THE LIVE BOX WAS THIS CASE (12-18). Its switch was on and its shell
    GROUP was off, so the capabilities block said "Shell is on: shell and
    execute_code run commands" while neither was in the turn's list - a true
    sentence about the build and a false one about the turn. Turn three worked
    because the model enabled the group first; turns one and two failed
    because nothing told it that was the move. So the on-line names the way
    back too, and it is true either way."""
    on = prompts.capabilities(_cfg(True))
    assert "delegate_task" in on
    assert "enable the shell group with use_toolsets" not in on


def test_enabling_the_group_is_what_makes_the_launcher_reachable(tmp_path):
    """The move the line names, at the predicate that decides it: with the
    switch on and the group off, the launcher is refused; with the group on it
    is offered. (The switch being off is a different case and is refused
    either way - that is the door test on the other branch.)"""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    try:
        off = SimpleNamespace(
            data_path=lambda p, _d=app.cfg.data_dir: os.path.join(_d, p),
            files=[], task_id=None, store=app.store, cfg=app.cfg,
            trace=lambda *a, **k: None, bump=lambda *a, **k: None,
            is_worker=False,
            enabled_toolsets=tools.front_default_toolsets() - {"shell"},
            disabled_toolsets=None, offered=None, front_admin_gate=True,
            read_only_task=False, no_screen=False)
        assert tools.tool_offered("start_command", off) is False
        on = SimpleNamespace(**{k: getattr(off, k) for k in dir(off)
                                if not k.startswith("__")})
        on.enabled_toolsets = tools.front_default_toolsets() | {"shell"}
        assert tools.tool_offered("start_command", on) is True
    finally:
        srv.stop()
