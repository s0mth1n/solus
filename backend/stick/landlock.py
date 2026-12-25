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
the feature is loaded there. `python3 -m stick.landlock` prints what it can
actually do on any box, and the ABI number decides which access bits exist.

THE LIST, WITH ITS REASONS PER LINE, IS ALSO IN docs/LANDLOCK-ALLOWLIST.md:
what git, ssh, python, npm, pip, cargo, curl and a login shell each read
outside their folder, which of those the wall allows, and which are refused
because their purpose is a credential. Change the list here and there
together.

WHAT IT MUST NOT BREAK (accepted on his box, 12-17). The shape that was
working before this module existed, and which the wall must not take away:
sandbox_state reads passed with no_proc and bwrap, workspace_root is
/var/lib/stick-work, and through shellrun.run as stick a bare `echo ok`, a
write to /tmp, and a mkdir plus a write in the working folder all return rc 0,
with /proc absent inside the namespace by design. That is the acceptance the
next change is measured against: a wall that makes any of those three fail is
not a wall, it is an outage. It is also why the allowlist allows /usr as a
whole rather than the venv: on his box the venv's python3 is a symlink to
/usr/bin/python3, so there is no venv tree to name.

WHERE IT IS ARMED, AND WHAT THAT MEANS FOR THE CLAIM. Only on a box where
bubblewrap cannot prove itself. On a box where bwrap passes - his box - bwrap
is the confinement and this wall is not armed at all: the namespace does not
contain the store, the secrets store or /etc/stick (measured 12-17: absent,
not denied, and every child inherits that, with no capability inside). The
shapes a name-based floor misses are caught THERE, by the namespace, not by
this module. What this module still does on such a box is one predicate and
no wall: bwrap binds whatever it is handed, so a workspace or working folder
that covers the data dir would put the store inside the namespace (measured:
`cat stick.db` returned it), and covers_store() is what refuses that bind.
The wall itself is the answer for the box that cannot run a namespace.

WHAT IT CANNOT DO, said plainly:
  - per-process and irreversible: apply it after the privilege drop and
    before exec, never in the daemon itself;
  - FILESYSTEM AND TCP, NOT "THE NETWORK". From ABI 4 a ruleset can also
    handle CONNECT_TCP, and with no rule allowing a port the kernel refuses
    every connect - which is what stops the command that reaches out without
    looking like a network command. It cannot touch UDP (landlock has no UDP
    rule), so a UDP datagram still goes out, and bind is left unhandled so a
    local server still starts. Both limits are measured by proof_network()
    rather than claimed here. The name-based network rule and, where it
    works, bwrap's --unshare-net are still the layer above;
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

# THE NETWORK HALF, from ABI 4. Two accesses only, and they are TCP: landlock
# has no UDP rule, so this can deny a TCP connect and cannot deny a UDP
# sendto - said plainly here and in the module docstring, because a command
# that can send a UDP datagram can still talk to the network.
NET_ABI = 4
NET_BITS = {"BIND_TCP": 1 << 0, "CONNECT_TCP": 1 << 1}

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


def ruleset_attr(version: int, deny_network: bool = False) -> bytes:
    """The ruleset attribute struct, sized for the ABI the kernel has.

    The network half of the struct arrived in ABI 4; before that the kernel
    knows an 8-byte struct and rejects a longer one with E2BIG. The network
    field is ZERO unless deny_network is asked for, which keeps the
    filesystem ruleset byte-for-byte what it was.

    With deny_network the CONNECT_TCP access is HANDLED and no rule allows
    any port, which is how landlock denies: a handled access with no rule
    beneath it is refused by the kernel. bind() is deliberately not handled -
    a listening socket is not a route out, and handling it would break every
    local server a command starts.
    """
    net = (NET_BITS["CONNECT_TCP"] if deny_network and version >= NET_ABI
           else 0)
    return struct.pack("QQ", handled_mask(version), net)[:16 if version >= 4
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


class UnsafeWorkspace(Exception):
    """A wall was asked for around a folder that covers the store."""


def _covers(entry_path: str, target: str) -> bool:
    """True when allowing *entry_path* would allow *target* too."""
    try:
        entry_path = os.path.realpath(str(entry_path))
        target = os.path.realpath(str(target))
    except OSError:
        return False
    return target == entry_path or target.startswith(entry_path.rstrip("/")
                                                     + "/")


def covers_store(data_dir: str, folder: str) -> str:
    """The refusal sentence when *folder* would put the store in reach.

    ONE RULE FOR BOTH CONFINEMENTS (12-17). A wall cannot be built around a
    folder that covers the app's own data folder, and bwrap cannot be talked
    out of binding one: it binds whatever it is handed. So the same predicate
    answers both, and both refuse with the same sentence.

    Measured on this box with bwrap passing and the wall not armed:
    STICK_WORKSPACE_ROOT set to the data dir put the store inside the
    namespace and `cat stick.db` returned it through the shell tool. The wall
    refused that shape; bwrap did not.
    """
    data_dir = str(data_dir or "")
    if not data_dir or not _covers(folder, data_dir):
        return ""
    return ("The folder this command would work in covers the app's own data "
            f"folder ({os.path.realpath(data_dir)}), so the command could "
            "read the store and the secrets store. Nothing was run and "
            "nothing was changed.")


def allow_list(cfg, workspace: str, extra_rw=()) -> list:
    """What a command on a REAL box legitimately needs, line by line.

    Not a blocklist of his paths - an allowlist, because a blocklist is what a
    scanner already is. Every line here is a path some command will need and
    every one of them is something the command could then also misuse, so the
    list stays short and each line says why it is there.

    Deliberately NOT in the list, each for a reason:
      - `/etc` as a folder: his provider keys and bot token are in
        /etc/stick/stick.env, so allowing the folder hands them over.
      - `$HOME` as a folder, for the same shape of reason.
      - `/tmp`: TMPDIR points into the scratch instead.
      - the data dir, and the store and secrets store in it.
      - CREDENTIAL STORES: ~/.git-credentials, ~/.netrc, ~/.npmrc,
        ~/.config/pip/pip.conf, ~/.docker/config.json, ~/.ssh/id_*. Their
        whole purpose is a secret for the network, and a command inside the
        wall has no network, so a tool that insists on one of them is a tool
        that could not have finished anyway. The rule that decides this list
        is: allow the config files a tool needs to RUN, never the ones whose
        purpose is a credential.
      - ~/.cargo (registry and config): not on his box today. If cargo ever
        runs there, ~/.cargo/registry is the line to add, read-only.

    THE LIST DESCRIBES THE BOX IT IS COMPUTED ON, NOT A NAMESPACE'S VIEW
    (12-17). It is built in the parent process, outside any namespace, and on
    the box that needs the wall - the one where bwrap could not prove itself,
    so there is no namespace there. A name for a path this box does not have
    is INERT rather than wrong: restrict() skips it, so it cannot fail the
    ruleset and it cannot deny anything. That is why a line can be right on
    one box and absent on another without a second list, and it is why
    nothing here needs to know which paths a different confinement would
    have mounted.
    """
    # A WALL AROUND THE STORE IS NOT A WALL (12-17). The real path is only
    # safe because tools.py sets the working folder to the scratch, and that
    # is a fact about a caller rather than about this module: with the folder
    # set to the data dir, `cat stick.db` returned the file. So the module
    # refuses to build a wall whose writable folder is the data dir or an
    # ancestor of it, and the caller has to say so instead of pretending.
    unsafe = covers_store(getattr(cfg, "data_dir", ""), workspace)
    if unsafe:
        raise UnsafeWorkspace(unsafe)
    out = [rule(workspace, "rw",
                "the command's own folder: the only place it may write")]
    seen = {os.path.realpath(workspace)}
    # HIS FOLDER, READ-WRITE, THE WAY BWRAP BINDS IT (main 12-19). bwrap binds
    # the workspace root read-write beside the working folder, and the shell's
    # own gates (a look inside his folder runs without a card, a change to it
    # cards) were written for that. On a box with no bubblewrap this wall is
    # the floor, and it named only the working folder - so `ls` of his folder
    # was "Permission denied" and an approved `echo hi > his/note.txt` never
    # landed. Each extra folder is judged by the same store rule first.
    for extra in extra_rw or ():
        if not extra:
            continue
        unsafe = covers_store(getattr(cfg, "data_dir", ""), extra)
        if unsafe:
            raise UnsafeWorkspace(unsafe)
        real = os.path.realpath(extra)
        if real not in seen:
            seen.add(real)
            out.append(rule(extra, "rw",
                            "his folder: bwrap binds it read-write too, and "
                            "the approval card governs a change to it"))

    def add(entry):
        # one line per real path: on a merged-usr box the venv is /usr and the
        # list would otherwise name the same tree twice with two reasons
        real = os.path.realpath(entry["path"])
        if entry["path"] and real not in seen:
            seen.add(real)
            out.append(entry)

    for tree, why in ((getattr(sys, "prefix", ""), "the venv Stick runs under"),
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
            # OPENSSL READS ITS CONFIG AT STARTUP (main 12-19): node treats an
            # unreadable one as fatal ("OpenSSL configuration error", exit
            # 13) even for a command that never opens a socket, and Debian's
            # /usr/lib/ssl/openssl.cnf is a symlink to this file. One file,
            # not /etc/ssl: the private keys folder sits beside it.
            ("/etc/ssl/openssl.cnf", "OpenSSL's config, read when any TLS "
                                     "library starts"),
            ("/etc/alternatives", "which interpreter a name points at"),
    ):
        add(rule(path, "file_ro", why))
    # TOOLS READ CONFIG FILES OUTSIDE THEIR FOLDER (12-17, found by driving
    # git inside the wall: `git init` returns 128 with "unknown error occurred
    # while reading the configuration files" because an unreadable
    # /etc/gitconfig is FATAL to git, not optional - and `git --version`
    # stayed green through it, which is why a version check was the wrong
    # proof). Each line here is a file a tool needs to RUN; none of them is a
    # directory, and none is a credential store.
    home = os.path.expanduser("~")
    for path, why in (
            ("/etc/gitconfig",
             "git's system config: git treats an unreadable one as fatal"),
            (os.path.join(home, ".gitconfig"),
             "his own git identity and settings"),
            (os.path.join(home, ".config", "git", "config"),
             "the XDG place git reads first"),
            ("/etc/ssh/ssh_config", "the system ssh client config"),
            ("/etc/ssh/ssh_config.d", "its drop-in directory"),
            ("/etc/ssh/ssh_known_hosts", "the system's known hosts"),
            (os.path.join(home, ".ssh", "config"),
             "how ssh finds a host; the keys in that folder stay denied"),
            (os.path.join(home, ".ssh", "known_hosts"),
             "which hosts ssh already trusts"),
    ):
        add(rule(path, "file_ro", why))
    # DEBIAN AND UBUNTU KEEP PART OF PYTHON IN /etc (main 12-19, found on a
    # box with no bubblewrap, where this wall is the floor):
    # /usr/lib/python3.X/sitecustomize.py is a symlink to
    # /etc/python3.X/sitecustomize.py, and landlock checks the resolved path.
    # So every python child printed "Error in sitecustomize ...
    # PermissionError" before its own first line - on exactly the distro his
    # VPS runs. The link's own target is allowed, read-only and as one file,
    # so nothing else in /etc comes with it.
    for target, why in sitecustomize_targets():
        add(rule(target, "file_ro", why))
    # a command's python may import packages installed for the user, and an
    # ImportError is the same class of breakage as git's fatal config
    try:
        import site
        user_site = site.getusersitepackages()
    except Exception:                      # noqa: BLE001
        user_site = ""
    if user_site:
        add(rule(user_site, "ro",
                 "packages installed for the user: a command's python may "
                 "import them"))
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


def sitecustomize_targets() -> list:
    """[(real path, why)] for every python startup hook that lives outside
    the trees the wall already allows - in practice Debian's and Ubuntu's
    /etc/python3.X/sitecustomize.py, reached through a symlink in
    /usr/lib/python3.X. Read off this box, so a box without the link gets no
    line at all."""
    import glob
    out = []
    links = set(glob.glob("/usr/lib/python3*/sitecustomize.py"))
    links |= set(glob.glob("/usr/local/lib/python3*/sitecustomize.py"))
    for link in sorted(links):
        if not os.path.islink(link):
            continue
        real = os.path.realpath(link)
        if real != link and os.path.isfile(real):
            out.append((real, "python's startup hook: " + link +
                        " is a symlink to it, and an unreadable one is an "
                        "error in every python child"))
    return out


def _access_for(entry: dict, handled: int) -> int:
    kind = entry["access"]
    names = {"rw": WRITE_DIR, "ro": READ_DIR, "exec": EXEC_DIR,
             "file_ro": FILE_RO, "file_rw": FILE_RW}.get(kind, READ_DIR)
    return _bits(names, handled)


def _is_file(entry: dict) -> bool:
    return entry["access"].startswith("file_")


def restrict(rules, deny_network: bool = False) -> str:
    """Restrict THIS process, for good. Call it after the privilege drop.

    `rules` is what allow_list() returns: [{"path", "access", "why"}]. Returns
    "" on success or the reason it could not be applied; a caller that asked
    for a wall and did not get one must hear it.
    """
    version = abi()
    if version <= 0:
        return probe()["why"]
    if deny_network and version < NET_ABI:
        # NOT A SILENT DOWNGRADE: a caller that asked for the network to be
        # denied and gets a filesystem wall instead has been given less than
        # it asked for, and that is the state this module refuses to pretend
        # about.
        return (f"this kernel's landlock has no network support (ABI "
                f"{version}, needs {NET_ABI}), so the network could not be "
                "denied")
    libc = _sys()
    handled = handled_mask(version)
    attr = ruleset_attr(version, deny_network=deny_network)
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
                # a name for a path this box does not have is inert, not an
                # error: the list describes a box, and a box without /proc
                # simply gets no rule for it (12-17)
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


def proof_network(targets, work=None) -> dict:
    """Does the wall stop a TCP CONNECT to these host:port pairs?

    The gap this closes is a command that reaches the network without looking
    like a network command - a python one-liner opening a socket, a URL built
    at run time - which no scanner can judge. For each target it tries the
    literal connect and, for the first one, a host assembled from character
    codes.

    It also MEASURES THE TWO LIMITS rather than claiming them: a UDP sendto is
    expected to be SENT (landlock has no UDP rule) and a local bind is expected
    to be BOUND (bind is not handled). Those two keys are in the result so the
    next person reads them from the box instead of from a comment.
    """
    import json
    import socket
    import tempfile
    st = probe()
    if not st["available"]:
        return dict(st, ruleset="not attempted", tcp={})
    if st["abi"] < NET_ABI:
        return dict(st, ruleset=f"no network support in ABI {st['abi']}",
                    tcp={})
    work = work or tempfile.mkdtemp(prefix="landlock-net-")
    os.makedirs(work, exist_ok=True)
    targets = [str(t) for t in targets]
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                # child
        try:
            os.close(r)
            why = restrict(allow_list(None, work), deny_network=True)
            out = {"ruleset": why or "ok", "tcp": {}}
            for i, target in enumerate(targets):
                host, _, port = target.rpartition(":")
                if not host:
                    host, port = target, "80"
                out["tcp"][target] = _try_connect(socket, host, int(port))
                if i == 0:
                    built = "".join(chr(n) for n in [ord(c) for c in host])
                    out["tcp"][target + " (built host)"] = _try_connect(
                        socket, built, int(port))
            # the two limits, measured
            try:
                u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                u.sendto(b"x", (targets[0].rpartition(":")[0] or "1.1.1.1", 53)
                         if targets else ("1.1.1.1", 53))
                out["udp"] = "SENT (landlock has no UDP rule: not covered)"
                u.close()
            except OSError as e:
                out["udp"] = "denied: " + (e.strerror or type(e).__name__)
            try:
                b = socket.socket()
                b.bind(("127.0.0.1", 0))
                b.listen(1)
                out["bind"] = "BOUND (bind is not handled: local servers work)"
                b.close()
            except OSError as e:
                out["bind"] = "denied: " + (e.strerror or type(e).__name__)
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
        got = {"ruleset": "the net proof child said nothing readable",
               "tcp": {}}
    return dict(st, **got)


def _try_connect(socket_mod, host: str, port: int, timeout: float = 3.0):
    try:
        s = socket_mod.create_connection((host, port), timeout=timeout)
        s.close()
        return "CONNECTED"
    except PermissionError:
        return "denied: Permission denied"
    except OSError as e:
        # a timeout or a refusal is NOT the wall: the wall answers EACCES.
        return "error: " + (e.strerror or type(e).__name__)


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
            # THE PROBE APPLIES THE REAL LIST, not a copy of it (12-17):
            # a second hand-written tree list is how gate 7 could delete /usr
            # in one place and leave the other, and it would have proved a
            # wall that the product does not build. The probe's own folder is
            # the workspace, so allow_list() with no config is exactly it.
            why = restrict(allow_list(None, inside))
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
    if "--net-proof" in sys.argv:
        wanted = [a for a in sys.argv[sys.argv.index("--net-proof") + 1:]
                  if not a.startswith("--")]
        got = proof_network(wanted)
        print(json.dumps(got, indent=2))
        rows = [v for k, v in (got.get("tcp") or {}).items()]
        ok = (got.get("ruleset") == "ok" and bool(wanted) and rows
              and all(str(r).startswith("denied") for r in rows))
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
