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
