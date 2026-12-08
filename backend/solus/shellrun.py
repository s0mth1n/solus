"""Shell execution with isolation (original code; pattern surveyed from
nanobot execution/sandbox.py and Hermes local.py env stripping).

- env: an allowlist, never the parent environment, so provider and bot
  keys are not in a command's reach.
- limits: rlimits (CPU, memory, file size, open files, processes) set in
  the child, new session so a timeout kills the whole process group.
- bubblewrap: when `bwrap` works on the host, the command sees a read-only
  system, a writable out dir and a private /tmp, and no network unless the
  command is a known network verb. Detected once, never required.
"""
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys

ENV_ALLOW = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
             "TMPDIR", "USER", "LOGNAME", "SHELL", "PYTHONIOENCODING",
             "VIRTUAL_ENV", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
_NET_VERBS = {"curl", "wget", "git", "pip", "pip3", "npm", "npx", "yarn",
              "pnpm", "ssh", "scp", "rsync", "apt", "apt-get", "ping",
              "nslookup", "dig", "uv", "cargo", "go", "gh"}
_NET_GIT = {"push", "pull", "fetch", "clone", "ls-remote", "submodule"}


def scrub_env(extra=()) -> dict:
    keep = set(ENV_ALLOW) | {x for x in extra if x}
    return {k: v for k, v in os.environ.items() if k in keep}


def wants_network(cmd: str) -> bool:
    """True when a command word is a known network tool. Everything else
    runs with the network unshared where bubblewrap is available."""
    for seg in re.split(r"[;&|\n]+|&&|\|\|", cmd or ""):
        try:
            toks = shlex.split(seg)
        except ValueError:
            toks = seg.split()
        toks = [t for t in toks if "=" not in t.split("/")[-1]
                or t.startswith("-")]
        if not toks:
            continue
        verb = os.path.basename(toks[0])
        if verb == "git":
            if any(t in _NET_GIT for t in toks[1:3]):
                return True
        elif verb in _NET_VERBS:
            return True
    return False


_bwrap_ok = None


def bwrap_available() -> bool:
    """bwrap exists AND can create the namespaces here (checked once)."""
    global _bwrap_ok
    if _bwrap_ok is None:
        exe = shutil.which("bwrap")
        ok = False
        if exe:
            try:
                r = subprocess.run(
                    [exe, "--ro-bind", "/", "/", "--unshare-net",
                     "--", "true"], capture_output=True, timeout=10)
                ok = r.returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
        _bwrap_ok = ok
    return _bwrap_ok


def bwrap_argv(cmd: str, cwd: str, shell: str, net: bool) -> list:
    out = os.path.abspath(cwd)
    argv = ["bwrap", "--new-session", "--die-with-parent",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts"]
    if not net:
        argv.append("--unshare-net")
    argv += ["--ro-bind", "/usr", "/usr"]
    for p in ("/bin", "/sbin", "/lib", "/lib64", "/etc/alternatives",
              "/etc/ssl", "/etc/pki", "/etc/resolv.conf", "/etc/hosts",
              "/etc/ld.so.cache", "/etc/passwd", "/etc/group",
              "/etc/localtime", "/etc/nsswitch.conf", sys.prefix,
              sys.base_prefix):
        if os.path.exists(p):
            argv += ["--ro-bind-try", p, p]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
             "--bind", out, out, "--chdir", out,
             "--setenv", "HOME", out, "--", shell, "-c", cmd]
    return argv


def _limits(cpu_s: int, mem_mb: int, fsize_mb: int, nproc: int):
    import resource

    def apply():
        def setl(which, soft):
            try:
                _, hard = resource.getrlimit(which)
                if hard != resource.RLIM_INFINITY:
                    soft = min(soft, hard)
                resource.setrlimit(which, (soft, hard))
            except (ValueError, OSError):
                pass
        setl(resource.RLIMIT_CPU, cpu_s)
        if mem_mb > 0:
            setl(resource.RLIMIT_AS, mem_mb * 1024 * 1024)
        setl(resource.RLIMIT_FSIZE, fsize_mb * 1024 * 1024)
        setl(resource.RLIMIT_NOFILE, 1024)
        if nproc > 0 and hasattr(resource, "RLIMIT_NPROC"):
            setl(resource.RLIMIT_NPROC, nproc)
        os.setsid()
    return apply


def run(cmd: str, cwd: str, timeout: int, out_file, *, env_extra=(),
        mem_mb: int = 2048, fsize_mb: int = 512, nproc: int = 512,
        sandbox: bool = True, net: bool | None = None):
    """Run cmd; returns (returncode, note). A timeout kills the process
    group (children too) and returns rc 124 with a note."""
    shell = os.environ.get("SHELL")
    if not shell or not os.path.exists(shell):
        shell = shutil.which("bash") or "/bin/sh"
    env = scrub_env(env_extra)
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    allow_net = wants_network(cmd) if net is None else net
    note = ""
    if sandbox and bwrap_available():
        argv = bwrap_argv(cmd, cwd, shell, allow_net)
        note = "" if allow_net else " (no network)"
        kw = {}
    else:
        argv = [shell, "-c", cmd]
        kw = {"cwd": cwd}
    pre = _limits(int(timeout) + 5, mem_mb, fsize_mb, nproc)
    p = subprocess.Popen(argv, env=env, stdout=out_file,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         preexec_fn=pre, **kw)
    try:
        p.wait(timeout=timeout)
        return p.returncode, note
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                p.wait(timeout=3)
                break
            except subprocess.TimeoutExpired:
                continue
        return 124, f" (timed out after {timeout}s, process group killed)"
