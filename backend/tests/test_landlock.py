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

from stick import landlock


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
    store = tmp_path / "data" / "stick.db"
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
    # A PYTHON THAT STARTS WITH AN ERROR IS NOT A PYTHON THAT RAN (main
    # 12-19): on Debian and Ubuntu sitecustomize.py is a symlink into
    # /etc/python3.X, and an unreadable one still exits 0 - so the exit code
    # alone stayed green while every python child printed a PermissionError.
    for cmd, res in report["ran"].items():
        assert "Error in sitecustomize" not in res["out"], (cmd, res)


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
    """`python3 -m stick.landlock --proof <paths>` is the command to run on
    his box: a file in the working folder must read, and the store and the
    secrets store must be stopped by BOTH spellings."""
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    work = tmp_path / "work"
    work.mkdir()
    mine = work / "mine.txt"
    mine.write_text("his own file\n")
    store = tmp_path / "stick.db"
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


def test_git_works_inside_the_wall(tmp_path, wall):
    """Found by driving it, not by reading: `git init` returned 128 with
    "unknown error occurred while reading the configuration files" because an
    unreadable /etc/gitconfig is fatal to git - and `git --version` stayed
    green through it, which is why a version check was the wrong proof."""
    import shutil
    import subprocess
    if not shutil.which("git"):
        pytest.skip("no git on this box")
    work = tmp_path / "repo"
    work.mkdir()
    report = _run_exec(work, [
        ["git", "init", "-q", "."],
        ["git", "-c", "user.name=t", "-c", "user.email=t@e",
         "commit", "--allow-empty", "-q", "-m", "inside the wall"],
        ["git", "status", "--short"],
        ["git", "log", "--oneline"],
    ])
    assert report["restrict_error"] == "", report
    for cmd, res in report["ran"].items():
        assert res["rc"] == 0, (cmd, res)
    assert "inside the wall" in report["ran"][
        "git log --oneline"]["out"], report


# ---------- the rule set itself, pinned ----------
# Gate 7 (12-17) removed "/usr" from both places it is allowed and every test
# stayed green, because /bin is a symlink into /usr on that box and python3
# still started. A behaviour test cannot tell whether a line is doing
# anything. These two tests assert what allow_list() COMPUTES, so the day
# someone drops a line - and every command still works on the machine where
# they tested it - this goes red.

_ETC_FILES = ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/nsswitch.conf",
              "/etc/passwd", "/etc/group", "/etc/hosts", "/etc/resolv.conf",
              "/etc/localtime", "/etc/ssl/certs", "/etc/ssl/openssl.cnf",
              "/etc/alternatives")
_TOOL_CONFIGS = ("/etc/gitconfig", "~/.gitconfig", "~/.config/git/config",
                 "/etc/ssh/ssh_config", "/etc/ssh/ssh_config.d",
                 "/etc/ssh/ssh_known_hosts", "~/.ssh/config",
                 "~/.ssh/known_hosts")
_TREES = ("/usr", "/bin", "/sbin", "/lib", "/lib64")
_DEVS_RW = ("/dev/null",)
_DEVS_RO = ("/dev/zero", "/dev/urandom", "/dev/random")


def _rules_for(tmp_path):
    from types import SimpleNamespace
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    cfg = SimpleNamespace(data_dir=str(tmp_path / "data"))
    return work, {(r["path"], r["access"])
                  for r in landlock.allow_list(cfg, str(work))}


def test_the_tree_list_contains_usr(tmp_path, monkeypatch):
    """The line gate 7 could delete with nothing going red: /usr has to be
    there for a box that is not merged-usr, where /bin is a real folder.

    THE VENV IS MOVED OUT OF THE WAY FIRST (12-17): on a box whose venv IS
    /usr the prefix line puts /usr back on its own, so a test that only looks
    for /usr there passes with the tree line deleted - which is exactly the
    hole gate 7 found, one level up. With sys.prefix pointing somewhere else,
    /usr can only come from the tree list."""
    venv = tmp_path / "venv"
    venv.mkdir()
    monkeypatch.setattr(landlock.sys, "prefix", str(venv))
    monkeypatch.setattr(landlock.sys, "base_prefix", str(venv))
    work, got = _rules_for(tmp_path)
    assert (str(venv), "exec") in got, sorted(got)
    assert ("/usr", "exec") in got, sorted(got)
    for tree in _TREES:
        assert (tree, "exec") in got, (tree, sorted(got))


def test_the_rule_set_is_exactly_what_it_says(tmp_path):
    """Nothing missing and nothing extra: the workspace read-write, the trees
    executable, the /etc and tool config files read-only, the /dev nodes, and
    /proc read-only. The two prefix entries may collapse into /usr on a box
    whose venv is /usr, which is the one tolerance."""
    import os as _os
    work, got = _rules_for(tmp_path)
    import sys
    expected = {(str(work), "rw")}
    expected |= {(t, "exec") for t in _TREES}
    expected |= {(p, "file_ro") for p in _ETC_FILES}
    expected |= {(_os.path.expanduser(p), "file_ro") for p in _TOOL_CONFIGS}
    expected |= {(p, "file_rw") for p in _DEVS_RW}
    expected |= {(p, "file_ro") for p in _DEVS_RO}
    expected |= {("/proc", "ro")}
    # the user site packages are a fact about this box's python, so they are
    # read out of it rather than written down here
    import site
    user_site = site.getusersitepackages()
    if user_site:
        expected.add((user_site, "ro"))
    # so is a distro python's startup hook that lives in /etc behind a
    # symlink (Debian, Ubuntu): one file, read-only, and only where it exists
    import glob
    for link in glob.glob("/usr/lib/python3*/sitecustomize.py") + glob.glob(
            "/usr/local/lib/python3*/sitecustomize.py"):
        if _os.path.islink(link) and _os.path.isfile(_os.path.realpath(link)):
            expected.add((_os.path.realpath(link), "file_ro"))
    prefixes = {(sys.prefix, "exec"), (sys.base_prefix, "exec")}
    missing = expected - got
    assert not missing, sorted(missing)
    extra = got - expected - prefixes
    assert not extra, sorted(extra)
    # and the prefixes are either present or collapsed into a tree above
    for prefix, access in prefixes:
        if (prefix, access) not in got:
            assert _os.path.realpath(prefix) in {
                _os.path.realpath(t) for t in _TREES}, (prefix, sorted(got))


def test_the_rule_set_does_not_name_a_credential_store_or_a_folder_it_refuses(
        tmp_path):
    """The four refusals and the credential stores, asserted as absences: a
    line added carelessly is as bad as a line dropped."""
    import os as _os
    work, got = _rules_for(tmp_path)
    paths = {p for p, _ in got}
    home = _os.path.expanduser("~")
    for bad in ("/etc", "/tmp", home, str(tmp_path / "data"),
                _os.path.join(home, ".git-credentials"),
                _os.path.join(home, ".netrc"),
                _os.path.join(home, ".npmrc"),
                _os.path.join(home, ".config", "pip", "pip.conf"),
                _os.path.join(home, ".docker", "config.json"),
                _os.path.join(home, ".ssh", "id_rsa")):
        assert bad not in paths, bad
    # and no allowed path is a folder that would cover one of them
    for p, access in got:
        if access in ("rw", "ro") and p not in ("/proc",):
            assert not any(b.startswith(p.rstrip("/") + "/")
                           for b in ("/etc/stick/stick.env",)), (p, access)


def test_node_starts_under_the_wall(tmp_path):
    """An official node build reads /etc/ssl/openssl.cnf at startup and treats
    an unreadable one as fatal (exit 13, "OpenSSL configuration error"), even
    for a one-liner that never opens a socket. Found on the floor (no
    bubblewrap) through the wasm tool, main 12-19."""
    import shutil
    from stick import wasm
    st = landlock.probe()
    if not st["available"]:
        pytest.skip("no landlock on this box: " + st["why"])
    node = shutil.which("node")
    if not node:
        pytest.skip("no node on this box")
    work = tmp_path / "work"
    work.mkdir()
    rules = landlock.allow_list(None, str(work))
    tree = wasm.runtime_tree(node)
    if tree:
        rules.append(landlock.rule(tree, "exec"))
    import subprocess
    p = subprocess.run([node, "-e", "console.log('node ok')"], cwd=str(work),
                       timeout=30, capture_output=True, text=True,
                       preexec_fn=lambda: landlock.restrict(rules))
    assert p.returncode == 0, (p.returncode, p.stderr[-400:])
    assert "node ok" in p.stdout
