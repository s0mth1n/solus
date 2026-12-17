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

import pytest

from solus import landlock, shellrun, wasm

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
    # the LINK is what has to fail, and it has to fail on THIS import: a host
    # that hands the module a callable wasi object links it, the module then
    # has no export to call, and this goes red on the different message
    assert "wasi_snapshot_preview1" in said, got
    assert ("not an object or function" in said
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
