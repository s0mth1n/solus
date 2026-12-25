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

WHAT A MODULE DECLARES IT MAY TOUCH (row 57, 12-18). A module's import section
is its own declaration: every name it can reach is in there, and nothing else
exists for it. The host reads that section before it runs anything and grants
exactly the imports it recognises - `env.log` and nothing else - so a module
that imports a filesystem, a socket or a clock is refused by name instead of
being handed the one import the host has and quietly failing somewhere else.
This is the shape the peer uses (Moltis, crates/tools/src/wasm_tool_runner.rs:
the component's own interface decides whether it is a pure tool or an http
tool, and the capability is chosen at construction, not granted ambiently),
without inventing a manifest file: the artifact is the manifest.
"""
import json
import os
import shlex
import shutil
import tempfile

MAX_MODULE_BYTES = 4 * 1024 * 1024

# THE WHOLE OF WHAT THIS HOST CAN HAND A MODULE. One log line, nothing else:
# no filesystem, no network, no clock, no randomness. A name that is not in
# here is refused rather than silently missing at instantiation.
HOST_IMPORTS = {("env", "log")}


def _uleb(blob: bytes, i: int) -> tuple[int, int]:
    """One unsigned LEB128, and where it ends."""
    shift = 0
    value = 0
    while True:
        if i >= len(blob):
            raise ValueError("the module ends inside a length")
        byte = blob[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7


def imports(blob: bytes) -> list:
    """Every import the module declares, as (module, field) pairs.

    The import section (id 2) is a vector of imports; each is a module name,
    a field name, a kind byte, and a kind-specific tail this parser does not
    need - it stops at the names, which is exactly what the host decides on.
    """
    if len(blob) < 8 or blob[:4] != b"\x00asm":
        raise ValueError("not a WebAssembly module")
    i = 8
    out = []
    while i < len(blob):
        section = blob[i]
        i += 1
        size, i = _uleb(blob, i)
        end = min(i + size, len(blob))
        if section == 2:
            count, i = _uleb(blob, i)
            for _ in range(count):
                names = []
                for _k in range(2):
                    length, i = _uleb(blob, i)
                    names.append(blob[i:i + length].decode("utf-8", "replace"))
                    i += length
                out.append(tuple(names))
                i += 1                      # the kind byte
                if i < end:
                    _idx, i = _uleb(blob, i)   # the type index
        i = end
    return out


def refused(needs) -> list:
    """The declared imports this host cannot grant, by name."""
    return sorted(f"{m}.{f}" for m, f in needs if (m, f) not in HOST_IMPORTS)

HOST_JS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2]);
const want = process.argv[3] || '';
const argJson = process.argv[4] || '[]';
const granted = JSON.parse(process.argv[5] || '[]');
let out = [];
// THE IMPORTS ARE THE GRANT, NOT A GUESS: the host hands over exactly the
// names the module declared and this host recognises. A module that declares
// nothing gets an empty object, so "no filesystem, no network" is a fact
// about the object it was given rather than a promise about the sandbox.
const imports = {};
for (const name of granted) {
  const dot = name.indexOf('.');
  const mod = name.slice(0, dot), field = name.slice(dot + 1);
  imports[mod] = imports[mod] || {};
  imports[mod][field] = (x) => { out.push(String(x)); };
}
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


def runtime_tree(exe: str) -> str:
    """The install prefix the runtime really lives in, or "".

    /usr/local/bin/node is often a symlink into /opt/node22/bin/node, or the
    binary sits under ~/.nvm/versions/node/vX/bin - and landlock checks the
    RESOLVED path. So the prefix is the parent of the real binary's bin/.

    ONLY A bin/ FOLDER'S PARENT, AND NEVER HOME OR / (main 12-19, review of
    PR #76). This used to fall back to the binary's own folder when it was
    not in a bin/, so ~/node gave $HOME - and ~/bin/node gives $HOME as
    bin/'s parent - which put ~/.ssh/id_*, ~/.git-credentials and ~/.netrc
    in the floor's wall, the files allow_list keeps out on purpose.
    covers_store only guards the data folder. So a binary outside a bin/
    gets no tree, and a tree that is or holds the home folder, is /, or
    holds /etc is refused: the runner then starts node with the floor's own
    allowlist and nothing added.
    """
    if not exe:
        return ""
    real = os.path.realpath(exe)
    bindir = os.path.dirname(real)
    if os.path.basename(bindir) != "bin":
        return ""
    tree = os.path.dirname(bindir)
    return "" if _too_wide(tree) else tree


def _homes() -> set:
    """Every folder that could be this user's home: $HOME and the passwd
    entry's, since a child can be handed either."""
    out = {os.path.expanduser("~")}
    try:
        import pwd
        out.add(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, OSError):
        pass
    return {h for h in out if h and h != "~"}


def _too_wide(tree: str) -> bool:
    """True when allowing *tree* would allow the home folder or /etc: it is
    one of them, holds one, or is /. Resolved paths, "/"-boundary compare."""
    tree = os.path.realpath(tree)
    if tree == "/":
        return True
    prefix = tree.rstrip("/") + "/"
    for target in _homes() | {"/etc"}:
        target = os.path.realpath(target)
        if target == tree or target.startswith(prefix):
            return True
    return False


def runtime_wall(exe: str, here: str, data_dir: str):
    """The landlock wall for one module run: the shell's own allowlist for
    the scratch folder, plus the runtime's own prefix, executable.

    WHY THIS EXISTS (main 12-19): on a box with no bubblewrap the landlock
    wall is the floor, and its allowlist names /usr, /bin and /lib - so a
    node installed under /opt or ~/.nvm (reached through a /usr/local/bin
    symlink) was refused at exec and every module "did not run (exit 126)".
    The runner knows exactly which binary it starts, so it allows that
    binary's prefix and nothing else. None when the wall cannot be built,
    which leaves shellrun to build (or refuse) its own.
    """
    try:
        from . import confinement, landlock
        wall = list(confinement.landlock_rules(here, data_dir))
        tree = runtime_tree(exe)
        if tree and os.path.isdir(tree) and not landlock.covers_store(
                data_dir, tree):
            wall.append(landlock.rule(tree, "exec",
                                      "the WebAssembly runtime this module "
                                      "runs under, where it is installed"))
        return wall
    except Exception:                      # noqa: BLE001 - shellrun decides
        return None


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
    try:
        with open(path, "rb") as f:
            declared = imports(f.read())
    except (OSError, ValueError) as e:
        return {"error": f"that file is not a wasm module: {e}"}
    denied = refused(declared)
    if denied:
        return {"error": "the module declares " + ", ".join(denied)
                         + ", which this host does not grant (it grants: "
                         + ", ".join(f"{m}.{f}" for m, f in sorted(HOST_IMPORTS))
                         + ")"}
    granted = [f"{m}.{f}" for m, f in declared]
    exe = runtime()
    if not exe:
        return {"error": "this box has no WebAssembly runtime (node is not "
                         "installed), so a wasm tool cannot run here"}
    here = tempfile.mkdtemp(prefix="stick-wasm-")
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
                json.dumps(list(args or [])), json.dumps(granted)))
            rc, note = shellrun.run(cmd, here, timeout, out, sandbox=True,
                                    net=False, data_dir=data_dir,
                                    landlock_allow=runtime_wall(
                                        exe, here, data_dir),
                                    landlock_deny_network=True)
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
