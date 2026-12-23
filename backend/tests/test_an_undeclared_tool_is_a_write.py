"""#387: a tool nobody classified is a write until it says otherwise.

agent._is_mutation returned False for any name outside a four-name list, so a
write tool somebody forgot to list was read-only by omission: it passed the
question-turn refusal and the verify-after-write check."""
import re

from stick import agent, tools

# what agent._MUTATE_TOOLS held on main before the declarations (12-23)
MAIN_WRITES = {"write_file", "edit_file", "apply_patch", "pdf"}


def _every_tool():
    src = open(tools.__file__, encoding="utf-8").read()
    names = set(re.findall(r'_fn\(\s*"([a-z_0-9]+)"', src)) | set(tools._IMPLS)
    try:
        from stick import phone
        names |= {t["function"]["name"] for t in phone.tools()}
    except Exception:
        pass
    return names


def test_a_tool_with_no_declaration_is_a_mutation():
    assert agent._is_mutation("a_tool_nobody_declared", "{}")
    assert agent._is_mutation("send_the_thing", '{"to": "x"}')


def test_every_tool_declares_its_kind():
    missing = sorted(n for n in _every_tool() if n != "shell"
                     and n not in tools.READ_ONLY_TOOLS
                     and n not in tools.WRITE_TOOLS)
    assert not missing, ("these tools say neither read nor write, so they "
                         f"are treated as writes: {missing}")
    assert not tools.READ_ONLY_TOOLS & tools.WRITE_TOOLS


def test_the_declarations_match_todays_list():
    assert set(tools.WRITE_TOOLS) == MAIN_WRITES
    for n in _every_tool() - {"shell"}:
        assert agent._is_mutation(n, "{}") == (n in MAIN_WRITES), n


def test_shell_still_reads_its_command_line():
    assert not agent._is_mutation("shell", '{"command": "ls -la"}')
    assert agent._is_mutation("shell", '{"command": "ls > out.txt"}')
    assert agent._is_mutation("shell", '{"command": "rm -rf build"}')
