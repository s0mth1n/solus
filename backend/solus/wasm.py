"""A tool as a sandboxed module instead of in-process Python.

A tool written in Python runs in this process with whatever this process can
reach. A tool written as a WebAssembly module cannot: the module has no
syscalls, no filesystem and no network of its own, and the only things it can
do are the imports the host hands it. This host hands it nothing but a log
line, so a module can compute and return a value and nothing else.

The module runs under node inside the same sandbox a shell command gets
(shellrun.run, bwrap, no network), so a module is confined twice: once by the
wasm boundary and once by the box. A box with no runtime says so by name rather
than failing as if the module were broken.
"""
import json
import os
import shlex
import shutil
import tempfile

MAX_MODULE_BYTES = 4 * 1024 * 1024

HOST_JS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2]);
const want = process.argv[3] || '';
const argJson = process.argv[4] || '[]';
let out = [];
const imports = { env: { log: (x) => { out.push(String(x)); } } };
WebAssembly.instantiate(src, imports).then(({ instance }) => {
  const name = want || ['run', 'main', '_start'].find(
    (n) => typeof instance.exports[n] === 'function');
  const fn = instance.exports[name];
  if (typeof fn !== 'function') {
    console.log(JSON.stringify({ error: 'no such export: ' + name }));
    return;
  }
  const args = JSON.parse(argJson);
  const value = fn(...args);
  console.log(JSON.stringify({ value: typeof value === 'bigint' ? Number(value) : value,
                               logged: out }));
}).catch((e) => console.log(JSON.stringify({ error: String((e && e.message) || e) })));
"""


def runtime() -> str:
    """The wasm runtime this box has, or "" when it has none."""
    return shutil.which("node") or ""


def run_module(module_path: str, export: str = "", args=None,
               timeout: int = 20, *, data_dir: str) -> dict:
    """Run one module and return {"value": ...} or {"error": ...}.

    THE MODULE RUNS FROM A COPY, NOT FROM WHERE IT LIVES (12-17). It used to
    run with the module's own folder as the sandbox's working folder, and
    bwrap binds the working folder read-write - so a module kept in the app's
    own data folder (which is where this tool tells the model to put one) put
    the store and the secrets store inside the namespace. A copy in a scratch
    folder removes that: the folder the module happens to live in stops being
    the folder the sandbox binds.

    data_dir is the app's own data folder, passed down so the runner can
    refuse any folder that would cover it. It is required, not defaulted: a
    default would be a silent way to skip that refusal.
    """
    from . import shellrun
    path = os.path.abspath(str(module_path))
    if not os.path.isfile(path):
        return {"error": f"no module at {path}"}
    if os.path.getsize(path) > MAX_MODULE_BYTES:
        return {"error": "that module is larger than 4 MB"}
    exe = runtime()
    if not exe:
        return {"error": "this box has no WebAssembly runtime (node is not "
                         "installed), so a wasm tool cannot run here"}
    here = tempfile.mkdtemp(prefix="solus-wasm-")
    module = os.path.join(here, os.path.basename(path))
    host = os.path.join(here, ".wasm-host.js")
    try:
        shutil.copyfile(path, module)
        with open(host, "w", encoding="utf-8") as f:
            f.write(HOST_JS)
        with open(os.path.join(here, ".wasm-out.json"), "w+",
                  encoding="utf-8") as out:
            # every piece quoted: the argument list is JSON and a bare
            # [2, 40] splits at the space, which reached the host as "[2,"
            # and parsed as nothing (found by running it, not by reading it)
            cmd = " ".join(shlex.quote(str(x)) for x in (
                exe, host, module, export or "",
                json.dumps(list(args or []))))
            rc, note = shellrun.run(cmd, here, timeout, out, sandbox=True,
                                    net=False, data_dir=data_dir)
            out.seek(0)
            lines = (out.read() or "").strip().splitlines()
        if rc != 0:
            return {"error": f"the module did not run (exit {rc}){note}"}
        for line in reversed(lines):
            try:
                got = json.loads(line)
            except ValueError:
                continue
            if isinstance(got, dict):
                return got
        return {"error": "the module printed nothing that parsed"}
    finally:
        shutil.rmtree(here, ignore_errors=True)
