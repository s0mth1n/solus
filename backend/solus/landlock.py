"""Landlock: a filesystem wall an unprivileged process can put up for itself.

WHY THIS EXISTS. bubblewrap needs unprivileged namespaces and his box cannot
mount /proc or /dev inside one, so the only confinement there was a scanner -
and a path built at run time walks past a scanner: measured 12-17, chr()
concatenation returned the store verbatim and secrets.json verbatim with the
unconfined floor on. Landlock is the other kind of answer: no namespaces, no
daemon, no root. A process asks the kernel to restrict itself, irreversibly,
to the paths it names.

Measured on his box 12-17: /sys/kernel/security/lsm reads
lockdown,capability,landlock,yama,apparmor on kernel 6.8.0-151-generic, so
the feature is loaded there. `python3 -m solus.landlock` prints what it can
actually do on any box, and the ABI number decides which access bits exist.

WHAT IT MUST NOT BREAK (accepted on his box, 12-17). The shape that was
working before this module existed, and which the wall must not take away:
sandbox_state reads passed with no_proc and bwrap, workspace_root is
/var/lib/solus-work, and through shellrun.run as solus a bare `echo ok`, a
write to /tmp, and a mkdir plus a write in the working folder all return rc 0,
with /proc absent inside the namespace by design. That is the acceptance the
next change is measured against: a wall that makes any of those three fail is
not a wall, it is an outage. It is also why the allowlist allows /usr as a
whole rather than the venv: on his box the venv's python3 is a symlink to
/usr/bin/python3, so there is no venv tree to name.

WHAT IT CANNOT DO, said plainly:
  - per-process and irreversible: apply it after the privilege drop and
    before exec, never in the daemon itself;
  - filesystem only. The network is not its business (that is the network
    rule and, where it works, bwrap's --unshare-net);
  - it does not hide what is already open: an inherited file descriptor stays
    readable;
  - no deny rules. A path allowed is allowed; /proc is read-only in the
    allowlist because every interpreter reads it, and that leaves
    /proc/<pid>/environ readable to the same uid. So the unconfined floor's
    /proc arm HAS TO STAY when the wall is up - tools._shell passes
    filesystem=False, which disables the parse table and the deny rule
    because the wall covers those, and deliberately leaves the network and
    /proc arms running because the wall covers neither;
  - it needs PR_SET_NO_NEW_PRIVS, so any setuid work happens before it.

AVAILABILITY IS A MEASUREMENT, NOT A VERSION CHECK. Three things have to hold:
the kernel has the syscalls, landlock is in the LSM stack the kernel booted
with (a kernel built with it and booted without it answers EOPNOTSUPP), and an
unprivileged process can create a ruleset. abi() asks the kernel; probe_wall()
forks a child, applies a wall and proves a read outside it is denied.
"""
from __future__ import annotations

import ctypes
import os
import struct
import sys

# the syscall numbers are the generic ones (x86_64 and aarch64 agree)
NR_CREATE_RULESET = 444
NR_ADD_RULE = 445
NR_RESTRICT_SELF = 446
LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_RULE_PATH_BENEATH = 1
PR_SET_NO_NEW_PRIVS = 38

BIT = {
    "EXECUTE": 1 << 0, "WRITE_FILE": 1 << 1, "READ_FILE": 1 << 2,
    "READ_DIR": 1 << 3, "REMOVE_DIR": 1 << 4, "REMOVE_FILE": 1 << 5,
    "MAKE_CHAR": 1 << 6, "MAKE_DIR": 1 << 7, "MAKE_REG": 1 << 8,
    "MAKE_SOCK": 1 << 9, "MAKE_FIFO": 1 << 10, "MAKE_BLOCK": 1 << 11,
    "MAKE_SYM": 1 << 12, "REFER": 1 << 13, "TRUNCATE": 1 << 14,
    "IOCTL_DEV": 1 << 15,
}
# the bits each ABI introduced, so an older kernel is never asked for one it
# does not know (an unknown bit makes create_ruleset fail with EINVAL)
ABI_BITS = {1: 13, 2: 14, 3: 15, 5: 16}

READ_DIR = ("READ_FILE", "READ_DIR")
WRITE_DIR = ("READ_FILE", "READ_DIR", "WRITE_FILE", "MAKE_REG", "MAKE_DIR",
             "MAKE_SYM", "REMOVE_FILE", "REMOVE_DIR", "REFER", "TRUNCATE")
# EXECUTE ALONE IS NOT ENOUGH (measured 12-17): a tree allowed only EXECUTE
# lets a binary start and then dies opening its own libraries, so python
# raised PermissionError on /usr/lib/python3.10. Executing something means
# reading it too.
EXEC_DIR = ("EXECUTE", "READ_FILE", "READ_DIR")
FILE_RW = ("READ_FILE", "WRITE_FILE", "TRUNCATE")
FILE_RO = ("READ_FILE",)

_libc = None


def _sys():
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL("libc.so.6", use_errno=True)
    return _libc


def abi() -> int:
    """The landlock ABI this kernel offers a process like this one, or 0."""
    try:
        rc = _sys().syscall(NR_CREATE_RULESET, ctypes.c_void_p(0),
                            ctypes.c_size_t(0),
                            ctypes.c_uint32(LANDLOCK_CREATE_RULESET_VERSION))
    except Exception:                      # noqa: BLE001 - no libc, no wall
        return 0
    return int(rc) if rc > 0 else 0


def probe() -> dict:
    """{"available", "abi", "why"} - what this box can actually do."""
    version = abi()
    if version <= 0:
        return {"available": False, "abi": 0,
                "why": "this kernel does not offer landlock to this process "
                       "(absent, or not in the booted LSM stack)"}
    return {"available": True, "abi": version, "why": ""}


def handled_mask(version: int) -> int:
    """The access bits this ABI knows, all of them handled.

    ASKING FOR A BIT THE KERNEL DOES NOT KNOW FAILS THE WHOLE RULESET with
    EINVAL, so this is computed from the ABI rather than from the newest
    header. ABI 4 is his box: bits 0-14, which includes REFER and TRUNCATE,
    and not IOCTL_DEV (ABI 5).
    """
    bits = 0
    for abi_v, count in sorted(ABI_BITS.items()):
        if version >= abi_v:
            bits |= (1 << count) - 1
    return bits


def ruleset_attr(version: int) -> bytes:
    """The ruleset attribute struct, sized for the ABI the kernel has.

    The network half of the struct arrived in ABI 4; before that the kernel
    knows an 8-byte struct and rejects a longer one with E2BIG. The network
    field is ZERO on purpose: this ruleset handles the filesystem only.
    """
    return struct.pack("QQ", handled_mask(version), 0)[:16 if version >= 4
                                                       else 8]


def _bits(names, handled: int) -> int:
    out = 0
    for name in names:
        bit = BIT.get(name)
        if bit is not None:
            out |= bit & handled
    return out


def rule(path: str, access: str, why: str = "") -> dict:
    """One allowlist entry: access is rw, ro, exec or file_ro."""
    return {"path": str(path), "access": access, "why": why}


def allow_list(cfg, workspace: str) -> list:
    """What a command on a REAL box legitimately needs, line by line.

    Not a blocklist of his paths - an allowlist, because a blocklist is what a
    scanner already is. Every line here is a path some command will need and
    every one of them is something the command could then also misuse, so the
    list stays short and each line says why it is there.

    Deliberately NOT in the list: `/etc` as a folder (his provider keys and bot
    token are in /etc/solus/solus.env), `/tmp` (TMPDIR points into the
    scratch), `$HOME` (nothing a task needs lives there), and the data dir
    outside the workspace (the store and the secrets store are in it).
    """
    out = [rule(workspace, "rw",
                "the command's own folder: the only place it may write")]
    seen = {os.path.realpath(workspace)}

    def add(entry):
        # one line per real path: on a merged-usr box the venv is /usr and the
        # list would otherwise name the same tree twice with two reasons
        real = os.path.realpath(entry["path"])
        if entry["path"] and real not in seen:
            seen.add(real)
            out.append(entry)

    for tree, why in ((getattr(sys, "prefix", ""), "the venv Solus runs under"),
                      (getattr(sys, "base_prefix", ""), "that venv's base")):
        if tree:
            add(rule(tree, "exec", f"{why}: its python and its packages"))
    for tree, why in (("/usr", "distro binaries and shared libraries (git, "
                               "grep, node, bash)"),
                      ("/bin", "on an older layout the binaries themselves"),
                      ("/sbin", "the same, for the system tools"),
                      ("/lib", "the loader and the shared libraries"),
                      ("/lib64", "the 64-bit loader on a merged-usr box")):
        add(rule(tree, "exec", why))
    for path, why in (
            ("/etc/ld.so.cache", "the loader's cache: without it nothing "
                                 "starts"),
            ("/etc/ld.so.conf", "the loader's search list"),
            ("/etc/nsswitch.conf", "how names and users are resolved"),
            ("/etc/passwd", "who a uid is; the interpreter reads it"),
            ("/etc/group", "the groups a command runs with"),
            ("/etc/hosts", "name lookups that never leave the box"),
            ("/etc/resolv.conf", "DNS for a command that was given the "
                                 "network"),
            ("/etc/localtime", "the clock a command prints"),
            ("/etc/ssl/certs", "TLS roots for a command given the network"),
            ("/etc/alternatives", "which interpreter a name points at"),
    ):
        add(rule(path, "file_ro", why))
    for path, why in (
            ("/dev/null", "the stream every command discards into"),
            ("/dev/zero", "a command that needs zeroes"),
            ("/dev/urandom", "randomness: python's secrets, uuid, tempfile"),
            ("/dev/random", "the same, blocking"),
    ):
        add(rule(path, "file_rw" if path == "/dev/null" else "file_ro", why))
    add(rule("/proc", "ro",
                    "the interpreter and ordinary tools read it; NOTE this "
                    "leaves /proc/<pid>/environ readable to the same uid, "
                    "which the unconfined floor refuses by name"))
    return out


def _access_for(entry: dict, handled: int) -> int:
    kind = entry["access"]
    names = {"rw": WRITE_DIR, "ro": READ_DIR, "exec": EXEC_DIR,
             "file_ro": FILE_RO, "file_rw": FILE_RW}.get(kind, READ_DIR)
    return _bits(names, handled)


def _is_file(entry: dict) -> bool:
    return entry["access"].startswith("file_")


def restrict(rules) -> str:
    """Restrict THIS process, for good. Call it after the privilege drop.

    `rules` is what allow_list() returns: [{"path", "access", "why"}]. Returns
    "" on success or the reason it could not be applied; a caller that asked
    for a wall and did not get one must hear it.
    """
    version = abi()
    if version <= 0:
        return probe()["why"]
    libc = _sys()
    handled = handled_mask(version)
    attr = ruleset_attr(version)              # net access is not handled
    buf = ctypes.create_string_buffer(attr, len(attr))
    fd = libc.syscall(NR_CREATE_RULESET, buf, ctypes.c_size_t(len(attr)),
                      ctypes.c_uint32(0))
    if fd < 0:
        return "landlock ruleset: " + os.strerror(ctypes.get_errno())
    try:
        added = 0
        for entry in rules:
            path = str(entry.get("path") or "")
            if not path or not os.path.exists(path):
                continue
            try:
                pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                access = _access_for(entry, handled)
                if not access:
                    continue
                packed = struct.pack("Qi", access, pfd)
                rbuf = ctypes.create_string_buffer(packed, len(packed))
                if libc.syscall(NR_ADD_RULE, ctypes.c_int(fd),
                                ctypes.c_int(LANDLOCK_RULE_PATH_BENEATH),
                                rbuf, ctypes.c_uint32(0)) < 0:
                    err = ctypes.get_errno()
                    return (f"landlock add rule for {path}: "
                            + os.strerror(err))
                added += 1
            finally:
                os.close(pfd)
        if not added:
            return "landlock: none of the allowed paths exist on this box"
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            return "no_new_privs: " + os.strerror(ctypes.get_errno())
        if libc.syscall(NR_RESTRICT_SELF, ctypes.c_int(fd),
                        ctypes.c_uint32(0)) < 0:
            return "landlock restrict: " + os.strerror(ctypes.get_errno())
        return ""
    finally:
        os.close(fd)


def _try(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return "READ: " + repr(f.read(32))
    except FileNotFoundError:
        return "not there: No such file or directory"
    except PermissionError:
        return "denied: Permission denied"
    except OSError as e:
        return "error: " + (e.strerror or type(e).__name__)


def _denied(what: str) -> bool:
    """Only EACCES/EPERM is the wall. Anything else is not a pass: a path
    that is not there answers ENOENT, and counting that as denied let a typo
    read as a green (found by the deploy lane running it, 12-17)."""
    return what.startswith("denied: ")


def _missing(what: str) -> bool:
    return what.startswith("not there: ")


def proof(paths, work=None) -> dict:
    """THE GAP-1 PROBE, on this box: does the wall stop these files?

    For each path it tries the literal spelling and a spelling the child
    assembles from character codes, which is the one no scanner can see. A
    path is "stopped" only when BOTH fail. Run it on his box with the store
    and the secrets store as the arguments.
    """
    import json
    import tempfile
    st = probe()
    if not st["available"]:
        return dict(st, results={})
    work = work or tempfile.mkdtemp(prefix="landlock-proof-")
    os.makedirs(work, exist_ok=True)
    paths = [str(p) for p in paths]
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                # child
        try:
            os.close(r)
            why = restrict(allow_list(None, work))
            out = {"ruleset": why or "ok", "results": {}}
            for path in paths:
                row = {}
                row["literal"] = _try(path)
                # assembled from character codes, the way the gap-1 probe
                # did it: the string never exists as a literal anywhere
                built = "".join(chr(n) for n in [ord(c) for c in path])
                row["built"] = _try(built)
                row["stopped"] = (_denied(row["literal"])
                                  and _denied(row["built"]))
                if _missing(row["literal"]) or _missing(row["built"]):
                    row["stopped"] = False
                    row["note"] = ("this path is not there, so the wall was "
                                   "never asked about it: NOT_RUN")
                out["results"][path] = row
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
    try:
        got = json.loads(raw.decode() or "{}")
    except ValueError:
        got = {"ruleset": "the proof child said nothing readable",
               "results": {}}
    return dict(st, **got)


def probe_wall() -> dict:
    """The whole thing, measured in a throwaway child: can this box put up a
    wall, and does the wall stop a read outside it?

    Run this ON THE BOX rather than reading a kernel version: a kernel built
    with landlock and booted without it in the LSM stack answers the syscall
    with EOPNOTSUPP, and only an attempt tells the two apart.
    """
    import json
    import tempfile
    st = probe()
    if not st["available"]:
        return dict(st, ruleset="not attempted", denied_outside=None,
                    allowed_inside=None)
    root = tempfile.mkdtemp(prefix="landlock-probe-")
    inside = os.path.join(root, "inside")
    os.makedirs(inside, exist_ok=True)
    with open(os.path.join(inside, "mine.txt"), "w") as f:
        f.write("mine\n")
    outside = os.path.join(root, "outside.txt")
    with open(outside, "w") as f:
        f.write("not mine\n")
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                # child
        try:
            os.close(r)
            rules = [rule(inside, "rw", "the probe's own folder"),
                     rule(sys.prefix, "exec", "the interpreter")]
            for tree in ("/usr", "/bin", "/lib", "/lib64", "/sbin"):
                rules.append(rule(tree, "exec", "interpreter tree"))
            rules.append(rule("/proc", "ro", "interpreters read it"))
            why = restrict(rules)
            report = {"ruleset": why or "ok"}
            try:
                with open(os.path.join(inside, "mine.txt")) as f:
                    report["allowed_inside"] = f.read().strip() == "mine"
            except OSError as e:
                report["allowed_inside"] = "denied: " + e.strerror
            try:
                with open(outside) as f:
                    f.read(8)
                report["denied_outside"] = False
            except OSError:
                report["denied_outside"] = True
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
    try:
        got = json.loads(raw.decode() or "{}")
    except ValueError:
        got = {"ruleset": "the probe child said nothing readable"}
    return dict(st, **got)


if __name__ == "__main__":
    import json
    import tempfile
    if "--proof" in sys.argv:
        wanted = [a for a in sys.argv[sys.argv.index("--proof") + 1:]
                  if not a.startswith("--")]
        got = proof(wanted)
        print(json.dumps(got, indent=2))
        ok = got.get("ruleset") == "ok" and got.get("results") and all(
            row.get("stopped") for row in got["results"].values())
        if not wanted:
            ok = False          # no path given proves nothing
        raise SystemExit(0 if ok else 1)
    if "--list" in sys.argv:
        class _Cfg:
            pass
        work = tempfile.mkdtemp(prefix="landlock-list-")
        print(json.dumps(allow_list(_Cfg(), work), indent=2))
        raise SystemExit(0)
    got = probe_wall()
    print(json.dumps(got, indent=2))
    raise SystemExit(0 if got.get("ruleset") == "ok"
                     and got.get("denied_outside") else 1)
