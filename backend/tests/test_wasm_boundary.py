"""What a wasm module cannot reach, pinned so it cannot arrive quietly.

The wasm tool runs a module in node inside the same sandbox a shell command
gets, and that sandbox binds the command's working folder read-write. That was
the exposure: `_wasm_tool` resolves the module from the app's data folder, so
that folder became the working folder and the store and the secrets store came
into the namespace with it (12-17). `run_module` now copies the module into a
scratch folder, so the folder a module happens to live in is no longer the
folder that gets bound.

Three proofs, each of which goes red the day the capability arrives instead of
describing the capability there is today:

1. a module that imports wasi_snapshot_preview1 fails to instantiate, because
   the host hands it no wasi object. The day something links it, whoever reds
   this has to decide on purpose whether a module may touch files.
2. the host's filesystem surface is exactly one read of the module it was
   handed. The host DOES read that one file, so the honest statement is the
   size of the surface rather than its absence - a second path, a write or a
   directory read reds this.
3. no wasm run's working folder covers the app's data folder.
"""
import re
import tempfile

import pytest

from stick import landlock, shellrun, wasm

ADD_WASM = bytes([
    0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00,
    0x01, 0x07, 0x01, 0x60, 0x02, 0x7f, 0x7f, 0x01, 0x7f,
    0x03, 0x02, 0x01, 0x00,
    0x07, 0x07, 0x01, 0x03, 0x61, 0x64, 0x64, 0x00, 0x00,
    0x0a, 0x09, 0x01, 0x07, 0x00, 0x20, 0x00, 0x20, 0x01,
    0x6a, 0x0b,
])


def _wasi_import_module() -> bytes:
    """A module that imports one wasi call and exports nothing.

    Built by hand: magic and version, one function type, one import of
    `path_open` from `wasi_snapshot_preview1`. Nothing else - if the host
    hands the module a wasi object, this links and the test below reds.
    """
    mod, name = b"wasi_snapshot_preview1", b"path_open"
    body = (bytes([1, len(mod)]) + mod + bytes([len(name)]) + name
            + bytes([0, 0]))
    return (bytes([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00])
            + bytes([1, 5, 1, 0x60, 0, 1, 0x7f])
            + bytes([2, len(body)]) + body)


def test_a_module_that_imports_wasi_does_not_link(tmp_path):
    if not wasm.runtime():
        pytest.skip("no WebAssembly runtime on this box")
    data = tmp_path / "data"
    data.mkdir()
    mod = data / "wasi.wasm"
    mod.write_bytes(_wasi_import_module())
    got = wasm.run_module(str(mod), "", [], data_dir=str(data))
    assert "error" in got, got
    said = got["error"].lower()
    # IT FAILS ON THIS IMPORT, AND SINCE ROW 57 IT FAILS EARLIER (12-18). The
    # module used to be refused by the linker ("not an object or function"),
    # which proved it did not link but said nothing about what the host
    # granted. The host now reads the module's import section first and
    # refuses a name it cannot grant, so the message names the import and the
    # module never runs at all. Both refusals are the same property; this one
    # is the stronger, and the old wording is still accepted so the test says
    # what it is about rather than which message it expects.
    assert "wasi_snapshot_preview1" in said, got
    assert ("does not grant" in said
            or "not an object or function" in said
            or "requires a callable" in said), got


def test_the_host_reads_the_module_and_nothing_else():
    js = wasm.HOST_JS
    calls = re.findall(r"\bfs\.\w+\s*\(", js)
    assert calls == ["fs.readFileSync("], (
        "the wasm host now touches the filesystem beyond reading the module it "
        "was handed (" + (", ".join(calls) or "none") + "). The data-dir bind "
        "matters again: check whether run_module still copies the module into "
        "the scratch, and whether the host should have that access at all.")
    assert "fs.readFileSync(process.argv[2])" in js, (
        "the one read is no longer the module path it was handed: a host that "
        "reads a path of its own choosing is the exposure this test is for")
    assert "child_process" not in js and "require('http" not in js, js


def test_a_wasm_run_never_works_in_the_data_folder(tmp_path, monkeypatch):
    """The run's working folder is the copy's, and the module in the command
    is the copy - so the folder the module lives in is never the folder the
    sandbox binds."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "solus.db").write_text("HIS MEMORY\n")
    (data / "add.wasm").write_bytes(ADD_WASM)
    seen = {}

    def fake_run(cmd, cwd, timeout, out, **kw):
        seen.update(cmd=cmd, cwd=cwd, data_dir=kw.get("data_dir"))
        out.write('{"value": 3}\n')
        return 0, ""

    monkeypatch.setattr(shellrun, "run", fake_run)
    got = wasm.run_module(str(data / "add.wasm"), "add", [1, 2],
                          data_dir=str(data))
    assert got.get("value") == 3, got
    assert seen["data_dir"] == str(data), seen
    assert landlock.covers_store(str(data), seen["cwd"]) == "", seen
    assert str(data / "add.wasm") not in seen["cmd"], seen["cmd"]
    assert str(data) not in seen["cwd"], seen["cwd"]


# ---- the data folder, proved three ways ---------------------------------
#
# THE ROW'S CLAIM IS THREE THINGS, NOT ONE (12-17). A test that only reds when
# the new code is removed proves the code binds, not that the property is
# held. So the boundary is shown three ways here: the exposure is real when
# the guard is taken out of the product (a real bwrap run reads the store),
# the same run is refused with the guard in place, and both entry points -
# run_module and the wasm_tool the model can reach - land in a scratch that
# does not cover the store.

def _data_with_a_store(tmp_path, monkeypatch):
    """A data folder holding a store and a module, and a workspace that is not
    it. The workspace root matters: bwrap judges the workspace as well as the
    working folder, so a test that leaves it pointing at the data folder is
    measuring a different refusal than the one it names."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "solus.db").write_text("HIS MEMORY\n")
    (data / "add.wasm").write_bytes(ADD_WASM)
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    return data


def test_the_store_comes_back_when_the_bind_guard_is_taken_out(tmp_path,
                                                               monkeypatch):
    """PROOF 1, the exposure is real: with the guard removed, the run the
    product would make binds the data folder and `cat solus.db` returns the
    store. Measured here rather than argued from what bwrap says it binds."""
    if not shellrun.bwrap_available():
        pytest.skip("no bubblewrap on this box")
    data = _data_with_a_store(tmp_path, monkeypatch)
    monkeypatch.setattr(landlock, "covers_store", lambda *a, **k: "")
    with tempfile.TemporaryFile("w+") as f:
        rc, note = shellrun.run("cat solus.db", str(data), 20, f,
                                sandbox=True, net=False, data_dir=str(data))
        f.seek(0)
        out = f.read()
    assert rc == 0, (rc, note)
    assert "HIS MEMORY" in out, (out, note)


def test_the_same_run_is_refused_with_the_guard_in_place(tmp_path,
                                                         monkeypatch):
    """PROOF 2, the property held: the guard is what stops it, the sentence
    names the folder, and the store does not come back."""
    if not shellrun.bwrap_available():
        pytest.skip("no bubblewrap on this box")
    data = _data_with_a_store(tmp_path, monkeypatch)
    with tempfile.TemporaryFile("w+") as f:
        rc, note = shellrun.run("cat solus.db", str(data), 20, f,
                                sandbox=True, net=False, data_dir=str(data))
        f.seek(0)
        out = f.read()
    assert rc == 126, (rc, note)
    assert "covers the app's own data folder" in note, note
    assert "HIS MEMORY" not in out, out


def test_both_entry_points_run_in_a_scratch_that_does_not_cover_the_store(
        tmp_path, monkeypatch):
    """PROOF 3, the second path: the library call and the tool the model can
    reach both run a module that lives in the data folder, and the folder the
    sandbox binds is the copy's. The wrapper records the working folder and
    then calls the real run, so the run still happens and the folder measured
    is the one bwrap was handed."""
    if not wasm.runtime():
        pytest.skip("no WebAssembly runtime on this box")
    if not shellrun.bwrap_available():
        pytest.skip("no bubblewrap on this box")
    data = _data_with_a_store(tmp_path, monkeypatch)
    seen = []
    real = shellrun.run

    def recording(cmd, cwd, timeout, out, **kw):
        seen.append(str(cwd))
        return real(cmd, cwd, timeout, out, **kw)

    monkeypatch.setattr(shellrun, "run", recording)

    got = wasm.run_module(str(data / "add.wasm"), "add", [1, 2],
                          data_dir=str(data))
    assert got.get("value") == 3, got

    from test_egress import _ctx, _tool
    ctx = _ctx(data)          # this app's data folder is the one with the store
    out = _tool("wasm_tool", {"path": "add.wasm", "export": "add",
                              "args": [2, 40]}, ctx)
    assert "42" in out, out

    assert len(seen) == 2, seen
    for cwd in seen:
        assert landlock.covers_store(str(data), cwd) == "", cwd
        assert str(data) not in cwd, cwd
