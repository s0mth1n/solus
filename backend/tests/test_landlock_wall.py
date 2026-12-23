"""The wall on the command's process, driven through the real shell tool.

This is the row's point: on a box where bubblewrap cannot prove itself, the
command runs inside a landlock wall, and the path that no scanner can see - a
string assembled at run time - is refused by the kernel. Measured on main
12-17 without the wall: the same command returned the store verbatim.

Every test here skips when the box offers no landlock, and says why: the
finding on such a box is the floor, not a green.
"""
import asyncio
import pathlib

import pytest

from stick import landlock, shellrun, tools
from stick.config import Config
from stick.store import Store


def _app(tmp_path, monkeypatch):
    """A no-wall box: the probe fails, so bwrap is out and landlock is the
    only thing that can confine anything."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed",
                                 "reason": "launcher_missing", "launcher": ""})
    data = tmp_path / "data"
    data.mkdir()
    (data / "solus.db").write_text("HIS MEMORY: a fact he told me\n")
    (data / "secrets.json").write_text('{"nvidia": "sk-live"}\n')
    (data / "out").mkdir()
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data), shell_timeout=30)
    ctx = tools.ToolContext(cfg, Store(str(data)))
    return cfg, ctx, data


def _built(path):
    return "".join("chr(%d)+" % ord(c) for c in str(path))[:-1]


def _shell(ctx, command, cwd):
    return str(asyncio.run(tools._IMPLS["shell"](
        {"command": command, "cwd": str(cwd)}, ctx, None)))


@pytest.fixture
def wall():
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    return st


def test_a_built_path_to_the_store_is_stopped_by_the_wall(tmp_path, monkeypatch,
                                                          wall):
    """THE GAP-1 PROBE, through the tool. The command builds the path from
    character codes, so no rule can see it; the wall is on the path."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, 'python3 -c "print(open(' + _built(data / "solus.db")
                  + ').read())"', data / "out")
    assert "Permission denied" in out, out
    assert "HIS MEMORY" not in out, out


def test_a_built_path_to_the_secrets_store_is_stopped_too(tmp_path,
                                                          monkeypatch, wall):
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, 'python3 -c "print(open(' + _built(
        data / "secrets.json") + ').read())"', data / "out")
    assert "Permission denied" in out, out
    assert "sk-live" not in out, out


def test_an_ordinary_command_still_runs_inside_the_wall(tmp_path, monkeypatch,
                                                        wall):
    """A wall that stops the interpreter is not a wall, it is an outage: the
    same child has to write and read its own folder."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, "echo hi > note.txt && cat note.txt", data / "out")
    assert "hi" in out, out
    assert "Permission denied" not in out, out


def test_the_note_says_which_confinement_it_has(tmp_path, monkeypatch, wall):
    """A wall is not a sandbox and the network is still the host's: the note
    must not say "nothing confines this command" next to a landlock wall, and
    must not claim a sandbox either."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell(ctx, "echo hi", data / "out")
    assert "landlock confines this command" in out, out
    assert "nothing confines this command" not in out, out
    # and since the network half landed the note says what happened to TCP,
    # and that UDP is not covered by it
    assert "denies its TCP connects" in out, out
    assert "UDP is not covered" in out, out


def test_without_a_wall_the_floor_still_refuses_what_it_can_see(tmp_path,
                                                                monkeypatch):
    """The floor is the fallback for a box without landlock. It cannot see a
    built path - that is the whole reason the wall exists - but it must still
    refuse the spellings it can read."""
    monkeypatch.setattr(landlock, "abi", lambda: 0)
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    # a spelling the path guard passes and only the floor reads as unsafe
    out = _shell(ctx, 'echo "$(unclosed', data / "out")
    assert out.startswith("I didn't run that"), out
    assert "cannot be read" in out, out
    assert "landlock" not in out, out


def test_a_detached_job_gets_the_wall_too(tmp_path, monkeypatch, wall):
    """A job outlives the turn and has no card, so it is the case a wall
    exists for. Driven through start_command and read from the job's own
    registry and log."""
    import time

    from stick import bgjob

    cfg, ctx, data = _app(tmp_path, monkeypatch)
    out = _shell_start(ctx, "python3 -c \"print(open(" + _built(
        data / "solus.db") + ").read())\"")
    assert "started #" in out, out
    jid = out.split("started #")[1].split(":")[0].strip()
    rows = bgjob._read_registry(str(data))
    assert rows[jid]["landlocked"] is True, rows[jid]
    log = pathlib.Path(rows[jid]["log"])
    for _ in range(100):
        if log.exists() and "Permission denied" in log.read_text(
                errors="replace"):
            break
        time.sleep(0.05)
    text = log.read_text(errors="replace") if log.exists() else ""
    assert "Permission denied" in text, text
    assert "HIS MEMORY" not in text, text


def _shell_start(ctx, command):
    return str(asyncio.run(tools._IMPLS["start_command"](
        {"command": command}, ctx, None)))


def test_the_proc_arm_stays_even_with_the_wall_up():
    """The wall allows /proc read-only, so /proc/<pid>/environ is readable to
    the same uid and the floor's arm is the guard for that spelling. The
    filesystem arms stand down when a wall is up; this one must not."""
    from types import SimpleNamespace

    from stick import unconfined

    cfg = SimpleNamespace(unconfined_refuse=True, data_dir="/tmp",
                          deny_paths=[])
    line = unconfined.refusal("cat /proc/1/environ", cfg, filesystem=False)
    assert line.startswith("I didn't run that"), line
    assert "environment" in line, line
    # and the network arm too, which the wall does not touch either
    assert unconfined.refusal("curl -s https://x.example", cfg,
                              filesystem=False)


def test_a_wall_around_the_store_is_refused_by_the_module(tmp_path):
    """The real path is safe only because tools.py sets the working folder to
    the scratch, and gate 6 showed what happens when it does not: with the
    folder set to the data dir, `cat solus.db` returned the file. The module
    now refuses to build that wall, so a future caller cannot pretend."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "solus.db").write_text("HIS MEMORY\n")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data))
    for bad in (str(data), str(data.parent)):
        with pytest.raises(landlock.UnsafeWorkspace):
            landlock.allow_list(cfg, bad)
    # its own child folder is the real shape and is fine
    (data / "out").mkdir()
    assert landlock.allow_list(cfg, str(data / "out"))


def test_the_shell_tool_refuses_when_its_folder_covers_the_store(
        tmp_path, monkeypatch, wall):
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    monkeypatch.setattr(tools, "_scratch", lambda ctx: str(data))
    before = (data / "solus.db").read_bytes()
    out = _shell(ctx, "cat solus.db", data / "out")
    assert "covers the app's own data folder" in out, out
    assert "Nothing was run" in out, out
    # THE SENTENCE IS NOT THE FACT (12-19): a shell that ran the command and
    # then printed the refusal passes every line above. The claim is about
    # the store, so read the store: its contents are not in the output, and
    # a command that tries to write to it leaves it byte for byte as it was.
    assert "HIS MEMORY" not in out, out
    tamper = _shell(ctx, "sh -c 'echo TAMPERED >> solus.db'", data / "out")
    assert "Nothing was run" in tamper, tamper
    assert (data / "solus.db").read_bytes() == before, (
        "the shell wrote to the store while saying it refused")
