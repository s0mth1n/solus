"""A tool that is a sandboxed module rather than in-process Python.

The module here is a four-line wasm binary that adds two numbers: no syscalls,
no filesystem, no network, one log import from the host. What it returns is all
it can do, and it runs inside the same sandbox a shell command gets.
"""
import os

from solus import tools, wasm
from test_egress import _ctx, _tool

ADD_WASM = bytes([
    0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00,
    0x01, 0x07, 0x01, 0x60, 0x02, 0x7f, 0x7f, 0x01, 0x7f,
    0x03, 0x02, 0x01, 0x00,
    0x07, 0x07, 0x01, 0x03, 0x61, 0x64, 0x64, 0x00, 0x00,
    0x0a, 0x09, 0x01, 0x07, 0x00, 0x20, 0x00, 0x20, 0x01,
    0x6a, 0x0b,
])


def _module(tmp_path, name="add.wasm"):
    p = os.path.join(str(tmp_path), name)
    with open(p, "wb") as f:
        f.write(ADD_WASM)
    return p


def test_a_module_runs_and_returns_its_value(tmp_path):
    if not wasm.runtime():
        import pytest
        pytest.skip("no WebAssembly runtime on this box")
    _module(tmp_path)
    out = _tool("wasm_tool", {"path": "add.wasm", "export": "add",
                              "args": [2, 40]}, _ctx(tmp_path))
    assert "42" in out, out


def test_a_module_with_no_such_export_says_so(tmp_path):
    if not wasm.runtime():
        import pytest
        pytest.skip("no WebAssembly runtime on this box")
    _module(tmp_path)
    out = _tool("wasm_tool", {"path": "add.wasm", "export": "nope",
                              "args": []}, _ctx(tmp_path))
    assert "error" in out.lower(), out
    assert "no such export" in out, out


def test_a_path_outside_my_folder_is_refused(tmp_path):
    out = _tool("wasm_tool", {"path": "/etc/add.wasm", "export": "add"},
                _ctx(tmp_path))
    assert "error" in out.lower() or "outside" in out.lower(), out


def test_a_box_with_no_runtime_says_which_it_is(tmp_path, monkeypatch):
    _module(tmp_path)
    monkeypatch.setattr(wasm, "runtime", lambda: "")
    got = wasm.run_module(os.path.join(str(tmp_path), "add.wasm"), "add",
                          [1, 1], data_dir=str(tmp_path))
    assert "no WebAssembly runtime" in got["error"], got


def test_the_tool_is_reachable():
    assert "wasm_tool" in tools._grouped()


def test_the_runtimes_own_prefix_is_in_the_floors_wall(tmp_path):
    """WHY (main 12-19): with no bubblewrap the landlock wall is the floor,
    and it names /usr, /bin and /lib. A node reached through a /usr/local/bin
    symlink into /opt (or ~/.nvm) was refused at exec, and every module "did
    not run (exit 126)". The runner allows the real binary's prefix - and
    never one that would cover the app's own data folder."""
    real = tmp_path / "opt" / "node9" / "bin"
    real.mkdir(parents=True)
    (real / "node").write_text("#!/bin/sh\n")
    links = tmp_path / "usrlocal" / "bin"
    links.mkdir(parents=True)
    (links / "node").symlink_to(real / "node")
    here = tmp_path / "here"
    here.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    assert wasm.runtime_tree(str(links / "node")) == str(tmp_path / "opt" /
                                                         "node9")
    wall = wasm.runtime_wall(str(links / "node"), str(here), str(data))
    got = {(r["path"], r["access"]) for r in wall}
    assert (str(tmp_path / "opt" / "node9"), "exec") in got, sorted(got)
    # the scratch folder is still the one writable place, and first
    assert wall[0]["path"] == str(here) and wall[0]["access"] == "rw"
    # a prefix that would put the store inside the wall is left out
    inside = tmp_path / "opt" / "node9" / "data"
    inside.mkdir()
    wall = wasm.runtime_wall(str(links / "node"), str(here), str(inside))
    assert str(tmp_path / "opt" / "node9") not in {r["path"] for r in wall}


def _fake_node(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    return str(path)


def test_a_node_kept_loose_in_home_opens_no_tree(tmp_path, monkeypatch):
    """WHY (main 12-19, review of PR #76): a node binary that is not inside a
    bin/ folder used to give its OWN folder as the runtime tree, so ~/node
    (or ~/bin/node, whose bin/'s parent is home) put the whole home folder in
    the floor's wall - ~/.ssh/id_*, ~/.git-credentials and ~/.netrc, the files
    allow_list keeps out on purpose. covers_store only guards the data dir,
    so nothing caught it. No tree is allowed for either shape."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("secret\n")
    monkeypatch.setenv("HOME", str(home))
    here = tmp_path / "here"
    here.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    loose = _fake_node(home / "node")
    in_bin = _fake_node(home / "bin" / "node")
    links = tmp_path / "usrlocal" / "bin"
    links.mkdir(parents=True)
    (links / "node").symlink_to(in_bin)
    for exe in (loose, in_bin, str(links / "node")):
        assert wasm.runtime_tree(exe) == "", exe
        wall = wasm.runtime_wall(exe, str(here), str(data))
        paths = {r["path"] for r in wall}
        assert str(home) not in paths, (exe, sorted(paths))
        assert not any(str(home).startswith(p.rstrip("/") + "/")
                       for p in paths if p != "/"), (exe, sorted(paths))


def test_a_tree_that_holds_home_or_etc_is_refused(tmp_path, monkeypatch):
    """A tree that CONTAINS the home folder is as bad as the home folder,
    and so is one that is / or holds /etc. Compared on resolved paths and on
    a "/" boundary, so /home/me2 is not mistaken for inside /home/me."""
    root = tmp_path / "box"
    home = root / "home" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    assert wasm.runtime_tree(_fake_node(root / "bin" / "node")) == ""
    assert wasm.runtime_tree(_fake_node(root / "home" / "bin" / "node")) == ""
    assert wasm.runtime_tree("/etc/bin/node") == ""
    assert wasm._too_wide("/")
    assert wasm._too_wide("/etc")
    assert wasm._too_wide(str(home))
    assert wasm._too_wide(str(root))
    # a sibling whose name merely starts with the home folder's is fine
    sibling = root / "home" / "me2"
    assert wasm.runtime_tree(_fake_node(sibling / "bin" / "node")) == str(
        sibling)


def test_an_ordinary_install_tree_is_still_allowed(tmp_path, monkeypatch):
    """The layouts PR #76 was for keep working: /opt/node-vX/bin/node, and
    nvm's ~/.nvm/versions/node/vX/bin/node (inside home, not home itself)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    assert wasm.runtime_tree("/opt/node-v22.11.0/bin/node") == \
        "/opt/node-v22.11.0"
    nvm = home / ".nvm" / "versions" / "node" / "v22.11.0"
    assert wasm.runtime_tree(_fake_node(nvm / "bin" / "node")) == str(nvm)
    here = tmp_path / "here"
    here.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    wall = wasm.runtime_wall(str(nvm / "bin" / "node"), str(here), str(data))
    assert (str(nvm), "exec") in {(r["path"], r["access"]) for r in wall}
