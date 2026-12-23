"""A command that printed nothing says so, instead of arriving as an empty
untrusted block (issue #318).

The tool result intended a bare head when there was no output
(`f"{head}\n{out}" if out else head`), but `wrap_untrusted` always returns a
block, so `out` was never empty: a silent command reached the model as

    <untrusted id="..." source="shell output">

    </untrusted>

with nothing saying the command printed nothing. An empty block cannot be
told apart from output that was never captured, which is the distinction the
lost-job work turns on.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from stick import tools  # noqa: E402
from stick.config import Config  # noqa: E402
from stick.store import Store  # noqa: E402


def _ctx(tmp_path):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data), shell_timeout=30, shell_sandbox=False)
    return tools.ToolContext(cfg, Store(str(data))), data


def _shell(ctx, command, cwd):
    return str(asyncio.run(tools._IMPLS["shell"](
        {"command": command, "cwd": str(cwd)}, ctx, None)))


def test_a_silent_command_says_it_printed_nothing(tmp_path):
    ctx, data = _ctx(tmp_path)
    out = _shell(ctx, "true", data)
    assert "printed nothing" in out, out
    assert "<untrusted" not in out, out


def test_a_command_with_output_is_still_a_block(tmp_path):
    ctx, data = _ctx(tmp_path)
    out = _shell(ctx, "echo hello", data)
    assert "<untrusted" in out, out
    assert "hello" in out, out
    assert "printed nothing" not in out, out


def test_a_command_whose_output_is_only_whitespace_says_it_too(tmp_path):
    ctx, data = _ctx(tmp_path)
    out = _shell(ctx, "printf '   \\n'", data)
    assert "printed nothing" in out, out
    assert "<untrusted" not in out, out
