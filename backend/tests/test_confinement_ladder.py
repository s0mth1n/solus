"""The confinement ladder: bwrap, then landlock, then firejail, then a refusal.

Row 49, 12-19. Before this, a shell command was confined by bubblewrap or by
nothing: ``shellrun.run`` asked one question and, when the answer was no, ran
the command with whatever was left. Every test here breaks one rung and checks
that the next one is what confines the command, or that the command does not
run at all.

THE LAST TEST IS THE ONE THIS FILE EXISTS FOR. It is written to be red on the
old behaviour (a box with no rung left ran the command with a note) and green
only when the command is refused with a reason. Each rung is proved by an
escape attempt, never by a binary being present: the landlock rung is measured
by reading a canary outside the wall, and the firejail rung by a fake launcher
that either confines (and passes) or does not (and is rejected).
"""
import os
import shutil
import stat
import subprocess
import tempfile

import pytest

from stick import confinement, landlock, sandbox, shellrun


def _no_bwrap(monkeypatch):
    """A box whose bubblewrap probe fails, whatever this box really has."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.setattr(shellrun, "_STATE", {}, raising=False)


def _no_landlock(monkeypatch):
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0,
                                 "why": "no landlock on this test's kernel"})
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "not attempted"})


def _no_firejail(monkeypatch):
    def gone(*a, **k):
        raise sandbox.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(sandbox, "resolve_launcher", gone)
    monkeypatch.setattr(sandbox, "probe_firejail",
                        lambda *a, **k: (False, "launcher_missing", ""))


def _go(cmd, cwd, data, **kw):
    kw.setdefault("data_dir", data)
    with tempfile.TemporaryFile() as f:
        rc, note = shellrun.run(cmd, cwd, 20, f, **kw)
        f.seek(0)
        return rc, note, f.read().decode("utf-8", "replace")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    confinement.reset()
    sandbox.reset_cache()
    sandbox.reset_firejail_cache()
    yield
    confinement.reset()
    sandbox.reset_cache()
    sandbox.reset_firejail_cache()


# ---- rung 1: bubblewrap, when its probe proves it -------------------------

def test_rung_one_is_bubblewrap_when_the_probe_proves_it():
    """The top rung is unchanged: bwrap first, and its own canary decides."""
    got = confinement.choose(shellrun.workspace_root())
    if shellrun.sandbox_state().get("state") != "passed":
        pytest.skip("this box has no provable bubblewrap: " + got["refusal"])
    assert got["rung"] == "bwrap" and got["proven"] is True
    assert got["tried"][0]["rung"] == "bwrap"
    assert got["refusal"] == ""


def test_the_ladder_is_walked_in_order_and_the_first_rung_that_holds_wins(
        monkeypatch, tmp_path):
    """ALL THREE HOLD AND BUBBLEWRAP IS STILL WHAT CONFINES THE COMMAND
    (12-20). The order is part of the claim, not an implementation detail: a
    box where every rung proves must run inside bubblewrap, not whichever
    rung is cheapest to start, because the rungs are not equally strong -
    bwrap unmounts what a command may reach, a landlock wall only allows, and
    firejail's flags are its own reading of the same job.

    Every rung here is really proved, not stubbed: bubblewrap and landlock on
    this box, firejail by a launcher that confines through bubblewrap. So this
    test is about the order alone - the escape attempts are the tests above.
    """
    if shellrun.sandbox_state().get("state") != "passed":
        pytest.skip("this box has no provable bubblewrap")
    if not landlock.probe()["available"]:
        pytest.skip("no landlock on this box")
    bwrap = shutil.which("bwrap", path=os.defpath)
    if not bwrap:
        pytest.skip("this box has no bwrap to build a confining fake with")
    launcher = _fake_launcher(tmp_path, _confining_body(bwrap))
    monkeypatch.setattr(sandbox, "resolve_launcher", lambda *a, **k: launcher)
    # the fake is a real jail: ask it, rather than assuming the body works
    assert sandbox.probe_firejail(str(tmp_path), launcher,
                                  use_cache=False)[0] is True
    got = confinement.choose(str(tmp_path / "ws"), str(tmp_path / "data"),
                             use_cache=False)
    assert got["rung"] == "bwrap", got
    assert [t["rung"] for t in got["tried"]] == ["bwrap"], got["tried"]


def test_landlock_wins_over_firejail_when_bubblewrap_does_not_hold(
        monkeypatch, tmp_path):
    """THE SECOND RUNG IS ASKED BEFORE THE THIRD (12-20). bwrap out, and both
    of the others holding: the wall confines the command, not the jail."""
    _no_bwrap(monkeypatch)
    if not landlock.probe()["available"]:
        pytest.skip("no landlock on this box")
    bwrap = shutil.which("bwrap", path=os.defpath)
    if not bwrap:
        pytest.skip("this box has no bwrap to build a confining fake with")
    launcher = _fake_launcher(tmp_path, _confining_body(bwrap))
    monkeypatch.setattr(sandbox, "resolve_launcher", lambda *a, **k: launcher)
    got = confinement.choose(str(tmp_path / "ws"), str(tmp_path / "data"),
                             use_cache=False)
    assert got["rung"] == "landlock", got
    assert [t["rung"] for t in got["tried"]] == ["bwrap", "landlock"], \
        got["tried"]


# ---- rung 2: landlock, and it has to stop a real escape -------------------

def test_rung_two_is_landlock_and_the_wall_really_bites(monkeypatch, tmp_path):
    """bwrap out, landlock in: the command runs inside the wall, and the wall
    is proved by trying the escape a command would try - reading a file
    outside the folder - rather than by asking the kernel what it supports."""
    _no_bwrap(monkeypatch)
    if not landlock.probe()["available"]:
        pytest.skip("no landlock on this box")
    data = tmp_path / "data"
    data.mkdir()
    canary = data / "solus.db"
    canary.write_text("HIS MEMORY\n")
    ws = tmp_path / "ws"
    ws.mkdir()
    got = confinement.choose(str(ws), str(data))
    assert got["rung"] == "landlock" and got["proven"] is True
    rc, note, out = _go(f"cat {canary}", str(ws), str(data))
    # THE ESCAPE FAILED, measured by the kernel and not by a rule: the wall
    # is what answered, so the file's own text is not in the output
    assert "HIS MEMORY" not in out, out
    assert "Permission denied" in out, out
    assert "landlock confines this command" in note, note
    # and the command can still work in its own folder: a wall that breaks
    # the interpreter is an outage, not a wall
    rc2, note2, out2 = _go("echo hi > note.txt && cat note.txt", str(ws),
                           str(data))
    assert rc2 == 0 and "hi" in out2, (rc2, out2)


def test_a_landlock_that_cannot_build_a_wall_is_not_a_rung(monkeypatch,
                                                          tmp_path):
    """The ABI is not the proof. A kernel that accepts the syscall and a wall
    that does not stop an outside read is a rung that would make the row green
    while confining nothing, so it is refused as a rung."""
    _no_bwrap(monkeypatch)
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": True, "abi": 6, "why": ""})
    # the escape attempt runs in a child process now (a fork inside this
    # process can deadlock with the test runner's threads), so the stub is on
    # the function that runs it
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "ok",
                                 "allowed_inside": True,
                                 "denied_outside": False})
    got = confinement.prove("landlock", str(tmp_path), "", use_cache=False)
    assert got["proven"] is False
    assert "did not stop a read outside itself" in got["why"], got


# ---- rung 3: firejail, proved by a jail that either holds or does not -----

def _fake_launcher(tmp_path, body: str) -> str:
    """A launcher on disk that behaves the way the test says it does."""
    path = tmp_path / "firejail"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def _confining_body(real_bwrap: str) -> str:
    """A fake that confines the way the real one is supposed to: it runs the
    command inside bubblewrap with a private tmpfs, and it hides the
    blacklisted folders by not binding them. It reads this argv's flags the
    way firejail does, which is the point: the probe has to be able to tell a
    jail that holds from a script that does not."""
    return (
        "args=\"$@\"\n"
        "cmd=\"\"\n"
        "ws=\"\"\n"
        "while [ $# -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    --read-write=*) ws=\"${1#--read-write=}\" ;;\n"
        "    --) shift; break ;;\n"
        "  esac\n"
        "  shift\n"
        "done\n"
        "exec " + real_bwrap + " --ro-bind / / --tmpfs /tmp --dev /dev "
        "--unshare-net --bind \"$ws\" \"$ws\" --chdir \"$ws\" -- \"$@\"\n")


def test_rung_three_is_firejail_and_a_jail_that_holds_is_used(monkeypatch,
                                                             tmp_path):
    """bwrap and landlock out, firejail in. The fake confines (through bwrap,
    so the confinement is real on this box) and the probe has to accept it."""
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    bwrap = shutil.which("bwrap", path=os.defpath)
    if not bwrap:
        pytest.skip("this box has no bwrap to build a confining fake with")
    launcher = _fake_launcher(tmp_path, _confining_body(bwrap))
    monkeypatch.setattr(sandbox, "resolve_launcher",
                        lambda *a, **k: launcher)
    got = confinement.choose(str(tmp_path / "ws"), str(tmp_path / "data"))
    assert got["rung"] == "firejail" and got["proven"] is True, got
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    rc, note, out = _go("echo hi", str(ws), str(tmp_path / "data"))
    assert "firejail confines this command" in note, note
    assert rc == 0 and "hi" in out, (rc, out)


def test_a_firejail_that_confines_nothing_is_not_a_rung(monkeypatch,
                                                       tmp_path):
    """The one outcome this rung must never produce: a launcher that is
    installed, reports itself active and confines nothing. The probe runs the
    escape and the script lets it through, so the rung is rejected and the
    ladder goes on to the refusal."""
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    # a script that skips the flags and runs the command, confining nothing:
    # the shape a broken or a fake jail has
    launcher = _fake_launcher(
        tmp_path,
        "while [ $# -gt 0 ]; do [ \"$1\" = \"--\" ] && { shift; break; }; "
        "shift; done\nexec \"$@\"\n")
    monkeypatch.setattr(sandbox, "resolve_launcher",
                        lambda *a, **k: launcher)
    got = sandbox.probe_firejail(str(tmp_path), launcher, use_cache=False)
    assert got[0] is False, got
    assert got[1] in ("probe_leaked", "probe_net_open", "probe_net_untested",
                      "probe_no_write"), got


def test_a_firejail_that_cannot_run_is_not_a_rung(monkeypatch, tmp_path):
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    launcher = _fake_launcher(tmp_path, "exit 127\n")
    got = sandbox.probe_firejail(str(tmp_path), launcher, use_cache=False)
    assert got[0] is False and got[1] == "probe_could_not_run", got


# ---- rung 4: the refusal, which is the point of the whole ladder ----------

def test_a_box_that_requires_a_sandbox_refuses_and_names_all_three(
        monkeypatch, tmp_path):
    """NOTHING LEFT, AND THE BOX ASKED FOR CONFINEMENT: the command does not
    run. The assertion that the output is empty and the code is 126 is what
    was red before the ladder existed on a box whose note merely said so."""
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    _no_firejail(monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir()
    marker = tmp_path / "ran"
    rc, note, out = _go(f"touch {marker}", str(ws), str(tmp_path / "data"),
                        require=True)
    assert rc == 126, (rc, note)
    assert not marker.exists(), "the command ran on a box with no confinement"
    assert out == "", out
    assert "refused" in note, note
    for word in ("bubblewrap", "landlock", "firejail", "Nothing was run"):
        assert word in note, (word, note)


def test_the_last_rung_runs_unconfined_and_says_so(monkeypatch, tmp_path):
    """NOTHING LEFT AND NOTHING REQUIRED: the command runs, and the result
    says plainly that nothing confined it.

    This is the rung that keeps a box without bubblewrap, landlock or firejail
    a working product instead of an agent that refuses every command. It is
    the opposite failure of the one the row started with: the old code ran
    here and the note was a parenthetical a reader could skim past, so the
    sentence has to name all three and say what running unconfined means.
    """
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    _no_firejail(monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir()
    rc, note, out = _go("echo hi", str(ws), str(tmp_path / "data"))
    assert rc == 0 and "hi" in out, (rc, out)
    assert "no sandbox on this box" in note, note
    assert "nothing confined this command" in note, note
    assert "its network is the host's own" in note, note
    # NO IDENTITY CLAIM IN THIS SENTENCE (12-19): who the command ran as is
    # measured at launch and said by the identity note, which is why the two
    # clauses used to contradict each other on a box that drops to a shell
    # user. This one says what it knows.
    assert "holds the keys" not in note, note
    for word in ("bubblewrap", "landlock", "firejail"):
        assert word in note, (word, note)


def test_the_unconfined_rung_is_never_chosen_when_a_sandbox_is_required(
        monkeypatch, tmp_path):
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    _no_firejail(monkeypatch)
    got = confinement.choose(str(tmp_path), str(tmp_path),
                             allow_unconfined=False)
    assert got["rung"] == "" and got["proven"] is False
    assert "nothing on this box can confine a shell command" in got["refusal"]


def test_the_doctor_style_line_says_which_rung(monkeypatch, tmp_path):
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    _no_firejail(monkeypatch)
    got = confinement.choose(str(tmp_path), str(tmp_path))
    assert got["proven"] is False
    assert "none of them confined a canary" in confinement.line(got), got


def test_the_unconfined_note_and_the_identity_note_never_disagree(
        monkeypatch, tmp_path):
    """ONE FACT, ONE CLAUSE (12-19).

    The unconfined rung's sentence used to carry its own identity claim ("it
    ran as the user that holds the keys") while shellrun appended the identity
    the command really had, so a box where the drop to the shell user works
    produced "... it ran as the user that holds the keys ... (runs as
    solus-shell)" - two clauses contradicting each other in one string.
    Integration measured it by handing shell_identity a droppable identity.
    Who the command ran as is one fact, measured at launch, and the identity
    note is where it is said.
    """
    _no_bwrap(monkeypatch)
    _no_landlock(monkeypatch)
    _no_firejail(monkeypatch)
    monkeypatch.setattr(shellrun, "shell_identity",
                        lambda *a, **k: {"can_drop": True, "set": True,
                                         "user": "solus-shell", "uid": 996,
                                         "gid": 989, "why": ""})
    # the drop itself is faked out: this test is about the sentence, and a
    # real setpriv to a uid that may not exist on the test box would fail the
    # command for a reason that has nothing to do with the note
    monkeypatch.setattr(shellrun, "drops", lambda ident=None: True)
    monkeypatch.setattr(shellrun, "_exec_prefix", lambda *a, **k: [])
    ws = tmp_path / "ws"
    ws.mkdir()
    rc, note, out = _go("echo hi", str(ws), str(tmp_path / "data"))
    assert rc == 0 and "hi" in out, (rc, out)
    # the identity clause says who it really ran as, once
    assert "runs as solus-shell" in note, note
    assert note.count("solus-shell") == 1, note
    # and the rung's own clause makes no claim about identity at all
    assert "holds the keys" not in note, note
    assert "nothing confined this command" in note, note


def test_his_folder_is_in_the_wall_read_write_as_bwrap_binds_it(
        tmp_path, monkeypatch):
    """WHY (main 12-19): bwrap binds his folder read-write beside the working
    folder, and the shell's gates were written for that. With no bubblewrap
    the wall is the floor, and it named only the working folder - `ls` of his
    folder was "Permission denied" and an approved write into it never
    landed. The wall names it now, under the same store rule."""
    work = tmp_path / "work"
    work.mkdir()
    his = tmp_path / "Stick"
    his.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(his))
    got = {(r["path"], r["access"])
           for r in confinement.landlock_rules(str(work), str(data))}
    assert (str(his), "rw") in got, sorted(got)
    assert (str(work), "rw") in got
    # a folder that is not there is not named (bwrap would not bind it)
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "nope"))
    got = {r["path"] for r in confinement.landlock_rules(str(work), str(data))}
    assert str(tmp_path / "nope") not in got
    # and a folder that covers the store is refused, never walled in
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path))
    with pytest.raises(landlock.UnsafeWorkspace):
        confinement.landlock_rules(str(work), str(data))
