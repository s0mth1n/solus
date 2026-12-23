"""The prompt says a command ask is a delegated task, in both shell states.

live 12-18, twice. First: "Run this in the background: sleep 300" on a box
whose shell group was off - the model improvised "I did not keep what you told
me about ...". Then, with the group on and a clearer prompt, it said "I have no
tool to run sleep 300 in the background. I can delegate a task for research, a
document, or code if you need one." That sentence was TRUE: the front carries
no shell tool at all (FRONT_TOOLS, 52 names, none of them shell, execute_code
or start_command), and its offer to delegate was the right move from the list
it had.

So the prompt says the right move rather than an impossible one: with the
shell on, a command or background-job ask is a delegate_task; with it off, it
cannot run and the model says so. Both are true of the build they describe,
which is the test here.
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stick import prompts, tools  # noqa: E402


def _cfg(shell_on: bool):
    return SimpleNamespace(shell_enabled=shell_on, browser_enabled=False,
                           phone_enabled=False, mail_enabled=False,
                           calendar_enabled=False, timezone="Asia/Calcutta",
                           data_dir="/tmp/x")


def test_with_the_shell_on_a_command_ask_is_a_delegate_task():
    block = prompts.capabilities(_cfg(True))
    line = [l for l in block.splitlines() if l.startswith("- Shell")]
    assert line, block
    assert "delegate_task" in line[0], line
    assert "use_toolsets" not in line[0], line


def test_with_the_shell_off_the_model_is_told_it_cannot_run_it():
    block = prompts.capabilities(_cfg(False))
    line = [l for l in block.splitlines() if l.startswith("- Shell")]
    assert line, block
    assert "cannot run" in line[0], line
    # and it is not told to enable a group whose tools the front never carries
    assert "use_toolsets" not in line[0], line


def test_the_front_really_has_no_shell_tool_to_offer():
    """The sentence the model wrote was true, and this is why: the front's own
    list carries no launcher, so delegating is the only correct move."""
    names = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    assert not ({"shell", "execute_code", "start_command"} & names)
    assert "delegate_task" in names
