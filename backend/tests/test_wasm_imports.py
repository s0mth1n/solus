"""A sandboxed tool declares what it may touch, and the host grants that only.

Row 57. The module's import section is its own declaration - every name it can
reach is in there - and the host reads it before it runs anything, grants
exactly the imports it recognises (env.log), and refuses the rest by name. The
shape is the peer's: Moltis decides pure-tool or http-tool from the component's
own interface and picks the capability at construction
(crates/tools/src/wasm_tool_runner.rs: `new` is "a pure-tool runner (no HTTP
capability)", `new_http` is the other, and `http_host: Option<HttpHostImpl>` is
the grant), so the artifact is the manifest and no separate file is invented.
"""
import os

from solus import shellrun, wasm


def _uleb(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _sec(sid, body):
    return bytes([sid]) + _uleb(len(body)) + body


def _module_bytes(mod="env", field="log"):
    """One import (mod.field, an i32-argument function) and run() -> i32."""
    types = _sec(1, _uleb(2) + b"\x60" + _uleb(1) + b"\x7f" + _uleb(0)
                 + b"\x60" + _uleb(0) + _uleb(1) + b"\x7f")
    imp = _sec(2, _uleb(1) + _uleb(len(mod)) + mod.encode()
               + _uleb(len(field)) + field.encode() + b"\x00" + _uleb(0))
    funcs = _sec(3, _uleb(1) + _uleb(1))
    exports = _sec(7, _uleb(1) + _uleb(3) + b"run" + b"\x00" + _uleb(1))
    body = (b"\x00" + b"\x41\x01" + b"\x10\x00" + b"\x41\x01" + b"\x0b")
    code = _sec(10, _uleb(1) + _uleb(len(body)) + body)
    return b"\x00asm\x01\x00\x00\x00" + types + imp + funcs + exports + code


def _write(tmp_path, blob, name="tool.wasm"):
    p = os.path.join(str(tmp_path), name)
    with open(p, "wb") as f:
        f.write(blob)
    return p


def test_the_import_list_is_the_modules_own_declaration(tmp_path):
    p = _write(tmp_path, _module_bytes())
    with open(p, "rb") as f:
        assert wasm.imports(f.read()) == [("env", "log")]


def test_the_host_grants_exactly_what_the_module_declares(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, timeout, out, **kw):
        seen["cmd"] = cmd
        out.write('{"value": 1, "logged": ["1"]}\n')
        out.flush()
        return 0, ""
    monkeypatch.setattr(shellrun, "run", fake_run)
    monkeypatch.setattr(wasm, "runtime", lambda: "/usr/bin/node")
    got = wasm.run_module(_write(tmp_path, _module_bytes()), "run", [],
                          data_dir=str(tmp_path))
    assert got.get("value") == 1, got
    assert seen["cmd"].rstrip().endswith("'[\"env.log\"]'"), seen["cmd"]


def test_a_module_that_declares_nothing_is_handed_nothing(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, timeout, out, **kw):
        seen["cmd"] = cmd
        out.write('{"value": 2}\n')
        out.flush()
        return 0, ""
    monkeypatch.setattr(shellrun, "run", fake_run)
    monkeypatch.setattr(wasm, "runtime", lambda: "/usr/bin/node")
    add = bytes([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00,
                 0x01, 0x07, 0x01, 0x60, 0x02, 0x7f, 0x7f, 0x01, 0x7f,
                 0x03, 0x02, 0x01, 0x00,
                 0x07, 0x07, 0x01, 0x03, 0x61, 0x64, 0x64, 0x00, 0x00,
                 0x0a, 0x09, 0x01, 0x07, 0x00, 0x20, 0x00, 0x20, 0x01,
                 0x6a, 0x0b])
    wasm.run_module(_write(tmp_path, add), "add", [2, 40], data_dir=str(tmp_path))
    assert seen["cmd"].rstrip().endswith("'[]'"), seen["cmd"]


def test_a_module_that_wants_what_the_host_cannot_grant_is_refused_by_name(
        tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the module was run anyway")
    monkeypatch.setattr(shellrun, "run", boom)
    got = wasm.run_module(_write(tmp_path, _module_bytes("env", "net")), "run",
                          [], data_dir=str(tmp_path))
    assert "env.net" in got["error"], got
    assert "env.log" in got["error"], got


def test_a_file_that_is_not_a_module_says_so(tmp_path):
    p = os.path.join(str(tmp_path), "not.wasm")
    with open(p, "wb") as f:
        f.write(b"this is not a wasm module")
    got = wasm.run_module(p, "run", [], data_dir=str(tmp_path))
    assert "not a wasm module" in got["error"], got


def test_a_module_that_imports_the_log_runs_and_the_log_comes_back(tmp_path):
    if not wasm.runtime():
        import pytest
        pytest.skip("no WebAssembly runtime on this box")
    got = wasm.run_module(_write(tmp_path, _module_bytes()), "run", [],
                          data_dir=str(tmp_path))
    assert got.get("value") == 1, got
    assert got.get("logged") == ["1"], got
