"""Row 63: the thing that runs must be the thing that was configured.

A stdio server is spawned with create_subprocess_exec, so argv[0] is one
program, never a command line. Measured on main 12-17, every wrong shape
was accepted at load and failed at spawn with the exception's name only:

    command "npx -y @acme/server"  -> cannot start server: FileNotFoundError
    command "/nope/missing-server" -> cannot start server: FileNotFoundError
    command "no-such-binary-xyz"   -> cannot start server: PermissionError

None of those names what was tried or who is at fault, and the last one is
simply wrong about the cause. The shapes are told apart at load now, with
the reason, and a program whose own file name contains a space is not one
of the bad shapes.
"""
import asyncio
import os
import stat
import sys

import pytest

from stick import mcp
from test_mcp import SERVER


def _cfg(tmp_path, **servers):
    import json
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps({"servers": servers}))
    return str(p)


def _problems(tmp_path, command, args=None):
    entry = {"transport": "stdio", "command": command}
    if args is not None:
        entry["args"] = args
    servers, problems = mcp.load_config(_cfg(tmp_path, s=entry))
    return [s.name for s in servers], problems


def test_a_command_line_in_the_command_field_is_refused_with_the_reason(
        tmp_path):
    names, problems = _problems(tmp_path, "npx -y @acme/server")
    assert names == [], names
    assert problems, "a command line was accepted as a program"
    note = problems[0].lower()
    assert "command line" in note, problems
    assert "args" in note, problems


def test_a_path_that_does_not_exist_is_refused_and_the_path_is_named(
        tmp_path):
    names, problems = _problems(tmp_path, "/nope/missing-server")
    assert names == [], names
    assert problems and "/nope/missing-server" in problems[0], problems


def test_a_bare_name_that_is_not_on_path_says_so(tmp_path):
    names, problems = _problems(tmp_path, "no-such-binary-xyz")
    assert names == [], names
    assert problems, "a missing program was accepted"
    note = problems[0].lower()
    assert "path" in note, problems
    # the old failure at spawn read PermissionError, which pointed at the
    # wrong cause entirely
    assert "permission" not in note, problems


def test_a_file_that_is_not_executable_says_so(tmp_path):
    script = tmp_path / "notexec"
    script.write_text("#!/bin/sh\nexit 0\n")
    os.chmod(script, stat.S_IRUSR | stat.S_IWUSR)
    names, problems = _problems(tmp_path, str(script))
    assert names == [], names
    assert problems and "not executable" in problems[0].lower(), problems


def test_a_program_whose_name_has_a_space_is_still_legal(tmp_path):
    # the file exists, so the space is part of its name and not a command
    # line: refusing this would break a working server
    spaced = tmp_path / "my server"
    spaced.write_text("#!/bin/sh\nexit 0\n")
    os.chmod(spaced, 0o755)
    names, problems = _problems(tmp_path, str(spaced))
    assert names == ["s"], (names, problems)
    assert problems == [], problems


def test_a_program_whose_name_has_a_space_runs_and_answers(tmp_path):
    # the load check taking a file at its word is not the same as the file
    # running: this starts the real thing and asks it for its tools, because
    # a path with a space in it is exactly the shape that used to break
    spaced = tmp_path / "my server"
    spaced.write_text("#!/usr/bin/env python3\n" + SERVER)
    os.chmod(spaced, 0o755)
    cfg = _cfg(tmp_path, s={"transport": "stdio", "command": str(spaced)})

    async def go():
        m = mcp.McpManager(cfg)
        await m.start()
        st = m.status()["servers"][0]
        names = [t["function"]["name"] for t in m.tools()]
        await m.close()
        return st, names

    st, names = asyncio.run(go())
    assert st["state"] == "ready", st
    assert any(n.endswith("__echo") for n in names), names


def test_an_ordinary_program_with_args_is_still_legal(tmp_path):
    names, problems = _problems(tmp_path, sys.executable, ["-c", "pass"])
    assert names == ["s"], (names, problems)
    assert problems == [], problems


def test_a_server_that_vanishes_after_load_names_the_command(tmp_path):
    # the load check cannot cover a binary removed between load and spawn:
    # the error still has to name what was tried, not just the exception
    gone = tmp_path / "gone-after-load"
    gone.write_text("#!/bin/sh\nexit 0\n")
    os.chmod(gone, 0o755)
    cfg = mcp.McpManager(_cfg(tmp_path, gone={"transport": "stdio",
                                             "command": str(gone)}))
    os.unlink(gone)          # it was there at load and is not there now
    import asyncio
    asyncio.run(cfg.start())
    st = cfg.status()["servers"][0]
    assert st["state"] == "error", st
    assert str(gone) in str(st.get("error") or ""), st
