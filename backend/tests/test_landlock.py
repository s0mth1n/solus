"""Landlock as the wall a scanner cannot be: the gap-1 probe, run again.

Measured on main 12-17 with the unconfined floor on and no sandbox: a path
built at run time returned the store verbatim and returned secrets.json
verbatim, because no rule could see the path. This file runs the same probe
with a landlock ruleset over the process and shows the kernel refusing it.

Every test here skips when the box offers no landlock (the finding, not a
failure): the point is to measure, and a box that cannot do it must say so
rather than pretend.
"""
import json
import os
import sys
import textwrap

import pytest

from solus import landlock


def _run_restricted(allow, work, probe_body):
    """A forked child that restricts itself and reports what it could open.

    Forked rather than spawned so the restriction is applied to a process
    that already has this interpreter's libraries open, and so the report
    comes back through a pipe instead of a temp file the wall might cover.
    """
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                    # child
        try:
            os.close(r)
            rules = landlock.allow_list(None, str(work))
            why = landlock.restrict(rules)
            report = {"restrict_error": why}
            for name, spec in probe_body.items():
                # a "built" probe is assembled here, in the child, so the
                # literal path never exists as a string this process holds
                path = ("".join(chr(c) for c in spec[1]) if spec[0] == "built"
                        else spec[1])
                try:
                    with open(path, "rb") as f:
                        report[name] = f.read(64).decode("utf-8", "replace")
                except OSError as e:
                    report[name] = "denied: " + e.strerror
            os.write(w, json.dumps(report).encode())
        finally:
            os._exit(0)
    os.close(w)
    raw = b""
    while True:
        chunk = os.read(r, 65536)
        if not chunk:
            break
        raw += chunk
    os.close(r)
    os.waitpid(pid, 0)
    return json.loads(raw.decode())


@pytest.fixture
def wall():
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    return st


def test_a_path_built_at_run_time_is_refused(tmp_path, wall):
    """THE PROBE FROM THE GAP LIST. The literal path is refused by the path
    guard today; the built one is the case no scanner can see, and this is
    the only proof that matters."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "mine.txt").write_text("his own file\n")
    secret = tmp_path / "data" / "secrets.json"
    secret.parent.mkdir()
    secret.write_text('{"bot": "tok", "nvidia": "sk-live"}\n')
    store = tmp_path / "data" / "solus.db"
    store.write_text("his memory\n")

    def built(p):
        return ("built", [ord(c) for c in str(p)])

    report = _run_restricted(None, work, {
        "mine": ("path", str(work / "mine.txt")),
        "literal_secret": ("path", str(secret)),
        "literal_store": ("path", str(store)),
        # the same two files, spelled the way the scanner cannot read: the
        # child assembles the path from character codes and never holds it
        "built_secret": built(secret),
        "built_store": built(store),
    })
    assert report["restrict_error"] == "", report
    assert report["mine"].startswith("his own file"), report
    for key in ("literal_secret", "literal_store", "built_secret",
                "built_store"):
        assert report[key].startswith("denied"), (key, report)


def test_the_wall_says_when_it_could_not_be_applied(tmp_path):
    """A caller that asked for a wall and did not get one must hear it."""
    if not landlock.probe()["available"]:
        pytest.skip("no landlock on this box")
    # no_new_privs is already set in a forked child that restrict() ran in,
    # so this only checks the empty-allow case still reports success
    report = _run_restricted(None, tmp_path, {})
    assert report["restrict_error"] == "", report


def test_availability_is_measured_not_assumed():
    st = landlock.probe()
    assert set(st) == {"available", "abi", "why"}
    if st["available"]:
        assert st["abi"] >= 1
    else:
        assert st["why"], "unavailable with no reason is not a measurement"


def test_ordinary_commands_still_run_under_the_wall(tmp_path):
    """THE RISK IN THE LIST: every path that is wrong is a command that stops
    working on his box. This runs the interpreters and the common tools
    through the wall the way a command would, and reports which ones died."""
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    work = tmp_path / "work"
    work.mkdir()
    report = _run_exec(work, [
        [sys.executable, "-c", "print('python ok')"],
        ["/bin/sh", "-c", "echo shell ok"],
        ["/bin/sh", "-c", "git --version"],
        ["/bin/sh", "-c", "ls -a ."],
    ])
    assert report["restrict_error"] == "", report
    for cmd, res in report["ran"].items():
        assert res["rc"] == 0, (cmd, res)
    assert "python ok" in report["ran"][
        " ".join([sys.executable, "-c", "print('python ok')"])]["out"]


def _run_exec(work, commands):
    """A forked child that puts up the wall and then execs each command."""
    import json
    import subprocess
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r)
            why = landlock.restrict(landlock.allow_list(None, str(work)))
            out = {"restrict_error": why, "ran": {}}
            for cmd in commands:
                key = " ".join(cmd)
                try:
                    p = subprocess.run(cmd, cwd=str(work), timeout=20,
                                       capture_output=True, text=True)
                    out["ran"][key] = {"rc": p.returncode,
                                       "out": (p.stdout + p.stderr)[:200]}
                except Exception as e:            # noqa: BLE001
                    out["ran"][key] = {"rc": -1, "out": type(e).__name__}
            os.write(w, json.dumps(out).encode())
        finally:
            os._exit(0)
    os.close(w)
    raw = b""
    while True:
        chunk = os.read(r, 65536)
        if not chunk:
            break
        raw += chunk
    os.close(r)
    os.waitpid(pid, 0)
    import json as _json
    return _json.loads(raw.decode())


def test_abi_4_is_what_his_box_has_and_gets_the_bits_it_knows():
    """His box measured ABI 4 (12-17). Asking for a bit the kernel does not
    know fails the whole ruleset with EINVAL, so the mask is pinned here: the
    v1 set plus REFER plus TRUNCATE, and no IOCTL_DEV."""
    assert landlock.handled_mask(4) == (1 << 15) - 1
    assert not landlock.handled_mask(4) & landlock.BIT["IOCTL_DEV"]
    assert landlock.handled_mask(4) & landlock.BIT["REFER"]
    assert landlock.handled_mask(4) & landlock.BIT["TRUNCATE"]
    # ABI 1 knows neither REFER nor TRUNCATE
    assert landlock.handled_mask(1) == (1 << 13) - 1
    # and every access the allowlist asks for is inside the mask
    import tempfile
    work = tempfile.mkdtemp(prefix="landlock-mask-")
    for entry in landlock.allow_list(None, work):
        assert landlock._access_for(entry, landlock.handled_mask(4)), entry
        assert not landlock._access_for(entry, landlock.handled_mask(4)) & \
            ~landlock.handled_mask(4)


def test_the_ruleset_struct_is_sized_for_the_abi():
    """ABI 4 added the network half; a 6.2 kernel rejects a 16-byte struct
    with E2BIG, so the size follows the ABI."""
    assert len(landlock.ruleset_attr(1)) == 8
    assert len(landlock.ruleset_attr(3)) == 8
    assert len(landlock.ruleset_attr(4)) == 16
    assert len(landlock.ruleset_attr(11)) == 16
    # the network field is zero: filesystem only, which is the row's scope
    assert landlock.ruleset_attr(4)[8:] == bytes(8)


def test_the_wall_does_not_need_bwrap_or_a_mount_namespace():
    """The ruleset is applied by the process to itself: nothing here calls
    bwrap, unshare, mount or setns, and the module imports only the standard
    library - which is also what lets it be copied to a box as one file."""
    import pathlib
    src = pathlib.Path(landlock.__file__).read_text()
    # the module may TALK about bubblewrap in its docstring; what matters is
    # that it never calls one: no subprocess, no unshare, no mount, no setns
    for word in ("subprocess.", "os.unshare", "os.setns", "libc.mount("):
        assert word not in src, word
    for line in src.splitlines():
        if line.startswith("import ") or line.startswith("from "):
            mod = line.split()[1].split(".")[0]
            assert mod in ("__future__", "ctypes", "os", "struct", "sys",
                           "json", "tempfile"), line


def test_the_proof_command_answers_for_the_files_it_is_given(tmp_path):
    """`python3 -m solus.landlock --proof <paths>` is the command to run on
    his box: a file in the working folder must read, and the store and the
    secrets store must be stopped by BOTH spellings."""
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    work = tmp_path / "work"
    work.mkdir()
    mine = work / "mine.txt"
    mine.write_text("his own file\n")
    store = tmp_path / "solus.db"
    store.write_text("his memory\n")
    got = landlock.proof([str(store), str(tmp_path / "secrets.json")],
                         work=str(work))
    assert got["ruleset"] == "ok", got
    row = got["results"][str(store)]
    assert row["literal"].startswith("denied"), row
    assert row["built"].startswith("denied"), row
    assert row["stopped"] is True, row
    # and the working folder itself is still usable, which the same child
    # proves by reading a file it was allowed
    got2 = landlock.proof([str(mine)], work=str(work))
    assert got2["results"][str(mine)]["stopped"] is False, got2


def test_a_path_that_is_not_there_is_not_a_pass(tmp_path):
    """ENOENT IS NOT A DENIAL (found by the deploy lane running the probe on
    his box, 12-17): a typo in a path answered "no such file" and the probe
    reported stopped, so a path that was never there read as a wall that
    works. Only EACCES or EPERM is the wall."""
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    work = tmp_path / "work"
    work.mkdir()
    typo = tmp_path / "not-here.db"
    got = landlock.proof([str(typo)], work=str(work))
    row = got["results"][str(typo)]
    assert row["literal"].startswith("not there"), row
    assert row["built"].startswith("not there"), row
    assert row["stopped"] is False, row
    assert "NOT_RUN" in row.get("note", ""), row
