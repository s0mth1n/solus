"""The confinement ladder for a shell command: bwrap, landlock, firejail, no.

WHY THIS EXISTS. Until 12-19 a shell command was confined by bubblewrap or by
nothing: ``shellrun.run`` asked one question (does bwrap prove itself here),
and when the answer was no the command ran with whatever was left, which on a
host without bwrap is nothing. The note said so, and a note is not a wall.
Every compared agent has more than one answer: NullClaw wraps argv in
bubblewrap, firejail, landlock or docker (tools/shell.zig), ZeroClaw carries
bubblewrap.rs, landlock.rs and seatbelt.rs, nanobot has its bwrap backend. So
this module is the ladder those agents have, in the order a typical Linux host
can actually walk:

  1. bubblewrap, when its own probe proves it confines here (solus/sandbox.py);
  2. landlock, when the kernel offers it to this process and a wall built from
     the real allowlist stops a canary outside itself (solus/landlock.py);
  3. firejail, when it is installed and its jail stops the same canary
     (solus/sandbox.py ``probe_firejail``);
  4. the last rung, which is not a confinement and is named as one: the
     command runs with nothing around it and the result carries a plain
     sentence saying that nothing confined it, who it ran as and that its
     network is the host's own. A box that sets shell_sandbox_required gets a
     refusal here instead, and so does any call that needs the network.

EVERY RUNG IS PROVED BY AN ESCAPE ATTEMPT, NOT BY A BINARY EXISTING. That is
the whole discipline of row 49, and it is why this module asks each mechanism
to confine a canary and to be denied access to something outside its own
folder. A launcher that is present and confines nothing fails its probe and the
ladder moves on; it never reports itself active. A rung that reports active
while confining nothing is worse than no rung at all, because it makes the row
green and the machine unsafe.

WHAT EACH PROOF MEASURES, per rung, so a reader can check the claim against the
mechanism rather than against this docstring:

  - bwrap: sandbox.probe() runs the argv a real command gets, with a canary
    outside the sandbox; the write inside must land and the canary must come
    back unchanged.
  - landlock: landlock.probe_wall() forks, applies the real allowlist, reads a
    file outside it (must be denied) and one inside it (must be allowed).
  - firejail: sandbox.probe_firejail() runs the jail with a canary inside a
    blacklisted directory, and requires the write inside to land, the canary
    to be unreadable and unwritable, and a TCP connect to fail.

A rung whose proof cannot run is not proven. That is the fail-closed reading
and it is the one that keeps the ladder honest: unknown is not a pass.

The choice is cached per (workspace, data dir), because two of the three proofs
fork a child, and ``reset()`` exists for tests and for a box whose launcher
changed under us.
"""
from __future__ import annotations

import os

RUNGS = ("bwrap", "landlock", "firejail")

# THE FOURTH RUNG IS NOT A CONFINEMENT, AND IT IS NOT HIDDEN (12-19). A box
# with none of the three still has to run a shell command: refusing every
# command turns a missing package into an agent that does not work, and the
# first thing the owner would notice is that his agent stopped. So the ladder
# ends in an unconfined run that SAYS SO in the result, which is honest and
# usable, and the boxes that asked for confinement in the first place
# (shell_sandbox_required) still get a refusal instead.
UNCONFINED = "unconfined"

NAMES = {"bwrap": "bubblewrap",
         "landlock": "landlock",
         "firejail": "firejail"}

_CACHE: dict = {}


def reset() -> None:
    """Forget every proof taken on this box."""
    _CACHE.clear()


def _key(rung: str, workspace: str, data_dir: str) -> tuple:
    return (rung, os.path.realpath(str(workspace or ".")),
            os.path.realpath(str(data_dir or "")))


def prove(rung: str, workspace: str, data_dir: str = "",
          use_cache: bool = True) -> dict:
    """{"rung", "proven", "why", "detail", "launcher"} for one rung.

    ``why`` is the plain clause a refusal can say ("bubblewrap is not
    installed"), and it is empty when the rung is proven. Nothing here trusts
    a version string or a file's existence: each rung is asked to confine.
    """
    key = _key(rung, workspace, data_dir)
    if use_cache and key in _CACHE:
        return dict(_CACHE[key])
    got = {"rung": rung, "proven": False, "why": "", "detail": "",
           "launcher": ""}
    try:
        if rung == "bwrap":
            got = _prove_bwrap(workspace)
        elif rung == "landlock":
            got = _prove_landlock(workspace)
        elif rung == "firejail":
            got = _prove_firejail(workspace)
        else:
            got["why"] = f"{rung} is not a confinement this product knows"
    except Exception as e:                 # noqa: BLE001 - unknown is not a pass
        got = {"rung": rung, "proven": False,
               "why": f"its check could not be run ({type(e).__name__}: {e})",
               "detail": "", "launcher": ""}
    if use_cache:
        _CACHE[key] = dict(got)
    return got


def _prove_bwrap(workspace: str) -> dict:
    from . import shellrun
    st = shellrun.sandbox_state()
    if st.get("state") == "passed":
        return {"rung": "bwrap", "proven": True, "why": "", "detail": "",
                "launcher": str(st.get("launcher") or "")}
    return {"rung": "bwrap", "proven": False,
            "why": shellrun.sandbox_reason(),
            "detail": str(st.get("detail") or ""),
            "launcher": str(st.get("launcher") or "")}


def _prove_landlock(workspace: str) -> dict:
    from . import landlock
    st = landlock.probe()
    if not st.get("available"):
        return {"rung": "landlock", "proven": False,
                "why": "landlock is not offered to this process by this "
                       "kernel",
                "detail": str(st.get("why") or ""), "launcher": ""}
    # THE ABI IS NOT THE PROOF (12-19). probe() answers what the syscall
    # accepts; the escape attempt is what decides. It runs in a SUBPROCESS and
    # not through landlock.probe_wall(), which forks: the app has an asyncio
    # loop and, under a test runner, timer threads, and a fork taken while a
    # thread holds a lock can deadlock the child with the parent waiting on
    # its pipe. `python3 -m solus.landlock` builds the real allowlist, applies
    # it, reads a file outside the wall and one inside it, and prints the
    # result; the wall has to have stopped the outside read.
    got = _run_landlock_probe()
    if got.get("ruleset") != "ok":
        return {"rung": "landlock", "proven": False,
                "why": "a landlock wall could not be built here",
                "detail": str(got.get("ruleset") or ""), "launcher": ""}
    if got.get("denied_outside") is not True or got.get("allowed_inside") is not True:
        return {"rung": "landlock", "proven": False,
                "why": ("a landlock wall was built and did not stop a read "
                        "outside itself"),
                "detail": str(got), "launcher": ""}
    return {"rung": "landlock", "proven": True, "why": "", "detail": "",
            "launcher": ""}


def _run_landlock_probe() -> dict:
    """The escape attempt, run in a child process: landlock's own self-test.

    Exit 0 means the wall was built, the file inside it was readable and the
    file outside it was denied. Anything else is the module's own JSON saying
    what happened, or nothing readable, and neither counts as a proof.
    """
    import json
    import subprocess
    import sys
    try:
        p = subprocess.run([sys.executable, "-m", "solus.landlock"],
                           capture_output=True, timeout=30,
                           env={"PATH": os.defpath, "LANG": "C.UTF-8",
                                "PYTHONPATH": os.path.dirname(os.path.dirname(
                                    os.path.abspath(__file__)))})
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ruleset": f"the escape attempt could not be run ({e})"}
    try:
        got = json.loads((p.stdout or b"").decode("utf-8", "replace") or "{}")
    except ValueError:
        return {"ruleset": "the escape attempt said nothing readable: "
                           + (p.stderr or b"").decode("utf-8", "replace")[:200]}
    return got


def _prove_firejail(workspace: str) -> dict:
    from . import sandbox
    try:
        launcher = sandbox.resolve_launcher(
            "firejail", "", writable_roots=(workspace,))
    except sandbox.SandboxError as e:
        words = {"launcher_missing": "firejail is not installed"}
        return {"rung": "firejail", "proven": False,
                "why": words.get(e.reason, "firejail is not usable here "
                                 f"({e.reason})"),
                "detail": "", "launcher": ""}
    proven, why, detail = sandbox.probe_firejail(workspace, launcher)
    return {"rung": "firejail", "proven": bool(proven),
            "why": "" if proven else _firejail_words(why, detail),
            "detail": detail, "launcher": launcher}


def _firejail_words(why: str, detail: str = "") -> str:
    words = {
        "launcher_missing": "firejail is not installed",
        "probe_leaked": "firejail was installed and did not hide a file "
                        "outside the command's folder",
        "probe_net_open": "firejail was installed and the command still "
                          "reached the network",
        "probe_net_untested": "firejail's check could not measure the "
                              "network half, so it is not known to withhold "
                              "it",
        "probe_no_write": "firejail was installed and a command could not "
                          "write in its own folder",
        "probe_could_not_run": "firejail is installed but its jail could not "
                               "be run here",
        "probe_failed": "firejail's check could not be run",
    }.get(why, why or "firejail could not be shown to confine anything")
    return words


def landlock_rules(workspace: str, data_dir: str = "") -> list:
    """The allowlist for a command in *workspace*, or UnsafeWorkspace.

    Raises landlock.UnsafeWorkspace when the folder would put the app's own
    data folder inside the wall, the same refusal bwrap gives for the same
    shape: a wall around the store is not a wall.
    """
    from . import landlock

    class _Cfg:
        pass

    cfg = _Cfg()
    cfg.data_dir = str(data_dir or "")
    # HIS FOLDER, MINUS THE SCRATCH ROOT, WHEN THE COMMAND LIVES IN IT (12-19,
    # issue #48). His folder is given read-write the way bwrap binds it, and
    # every job's folder lives inside it - so a job confined by this wall could
    # write every other job's folder, measured with two real jobs. A landlock
    # wall can only allow, so the exception is expressed by naming his folder's
    # entries instead of the folder: everything he has stays writable, and the
    # branch that holds the scratch (and with it every sibling job folder) is
    # the one thing left out.
    return landlock.allow_list(cfg, workspace,
                               extra_rw=_his_folder_without_the_scratch(workspace))


def _his_folder_without_the_scratch(workspace: str) -> tuple:
    """His folder as writable paths, with the per-job scratch left out.

    Only when the command's own folder is inside the scratch root: a command
    working in his folder has no sibling job folder to protect, and giving it
    the folder whole is what the shell's gates expect.
    """
    from . import shellrun
    folders = his_folder()
    if not folders:
        return ()
    try:
        root = os.path.realpath(shellrun.scratch_root())
        here = os.path.realpath(workspace)
    except OSError:
        return folders
    if not (here == root or here.startswith(root + os.sep)):
        return folders

    def split(folder: str, depth: int = 0) -> list:
        real = os.path.realpath(folder)
        if real == root:
            # THE SCRATCH ROOT ITSELF IS NEVER NAMED: naming it would allow
            # every job folder inside it, which is the hole this exists for.
            # The command's own folder is the first rule, named before this.
            return []
        covers = root.startswith(real + os.sep)
        if not covers:
            return [folder]
        if depth > 6 or not os.path.isdir(real):
            return []
        out = []
        try:
            names = sorted(os.listdir(real))
        except OSError:
            return []
        for name in names:
            out.extend(split(os.path.join(real, name), depth + 1))
        return out

    out = []
    for folder in folders:
        out.extend(split(folder))
    return tuple(out)


def his_folder() -> tuple:
    """(his folder,) when it is a real folder to give a command, else ().

    The same condition bwrap_argv binds it under: a sane setting and a folder
    that exists. A wall that named a folder bwrap would not bind would be a
    wider confinement than the rung above it.
    """
    from . import shellrun
    try:
        if shellrun.workspace_ready():
            return (shellrun.workspace_root(),)
    except Exception:                      # noqa: BLE001 - no folder, no rule
        pass
    return ()


def firejail_argv(cmd: str, cwd: str, shell: str = "/bin/sh", *,
                  launcher: str, net: bool = False, data_dir: str = "",
                  extra_rw=()) -> list:
    """The firejail argv for one command (sandbox.firejail_argv's shape)."""
    from . import sandbox
    blacklist = [p for p in (data_dir, _env_dir()) if p and os.path.exists(p)]
    return sandbox.firejail_argv(cmd, cwd, cwd, launcher=launcher, net=net,
                                 shell=shell, extra_rw=extra_rw,
                                 blacklist=blacklist)


def _env_dir() -> str:
    """The folder the app's own env file lives in, when it is named."""
    path = str(os.environ.get("SOLUS_ENV_FILE") or "").strip()
    if not path:
        return ""
    return os.path.dirname(os.path.abspath(path))


def choose(workspace: str, data_dir: str = "", use_cache: bool = True,
           allow_unconfined: bool = True) -> dict:
    """Walk the ladder and answer which rung confines a command here.

    {"rung": "bwrap"|"landlock"|"firejail"|"unconfined"|"", "proven": bool,
     "launcher": str, "tried": [proof, ...], "refusal": str, "note": str}

    ``proven`` is about CONFINEMENT and stays False for the last rung, so no
    caller can mistake "it ran" for "it was confined". ``note`` is the plain
    sentence the result carries when nothing confined the command.

    ``tried`` carries every rung's own answer, proven or not, so the sentence
    a refusal says can name all three instead of guessing which one was
    missing. ``refusal`` is the clause to say when nothing is proven, and it
    is empty when something is.
    """
    tried = []
    for rung in RUNGS:
        got = prove(rung, workspace, data_dir, use_cache=use_cache)
        tried.append(got)
        if got.get("proven"):
            return {"rung": rung, "proven": True,
                    "launcher": str(got.get("launcher") or ""),
                    "tried": tried, "refusal": "", "note": ""}
    if allow_unconfined:
        return {"rung": UNCONFINED, "proven": False, "launcher": "",
                "tried": tried, "refusal": "", "note": unconfined_note(tried)}
    return {"rung": "", "proven": False, "launcher": "", "tried": tried,
            "refusal": refusal(tried), "note": ""}


def unconfined_note(tried) -> str:
    """What the result says when the command ran with nothing around it.

    The whole point of the fourth rung is that it is not quiet: the sentence
    names the three things that were tried and what each said, so a reader
    cannot mistake this for a confined run.
    """
    parts = []
    for row in tried or ():
        name = NAMES.get(row.get("rung"), str(row.get("rung") or "a rung"))
        why = str(row.get("why") or "").strip().rstrip(".")
        if why.lower().startswith(name.lower()):
            why = why[len(name):].lstrip(" :")
        parts.append(f"{name} {why}" if why else name)
    said = "; ".join(parts) or "no confinement was available"
    # NO IDENTITY CLAIM HERE (12-19). This sentence used to say "it ran as the
    # user that holds the keys", and shellrun appends its own identity clause
    # from the identity the command really had - so on a box where the shell
    # user drop works the result read "it ran as the user that holds the keys
    # ... (runs as solus-shell)", two clauses that contradict each other in
    # one string. Who it ran as is one fact, it is measured at launch, and
    # _identity_note is where it is said. This rung says what it does know:
    # nothing confined the command, and the network was the host's own.
    return ("no sandbox on this box (" + said + "): nothing confined this "
            "command, and its network is the host's own")


def refusal(tried) -> str:
    """The one sentence a box with no rung left says, naming all three.

    A refusal that says only "no sandbox" sends the next person to check one
    package. Each rung's own answer is in here, so the sentence says which
    three things were tried and what each one said.
    """
    parts = []
    for row in tried or ():
        name = NAMES.get(row.get("rung"), str(row.get("rung") or "a rung"))
        why = str(row.get("why") or "").strip().rstrip(".")
        if why.lower().startswith(name.lower()):
            # the rung's own sentence already names it ("bubblewrap is not
            # installed"); naming it twice reads like a stutter
            why = why[len(name):].lstrip(" :")
        parts.append(f"{name} {why}" if why else name)
    said = "; ".join(parts) or "no confinement was available"
    return ("nothing on this box can confine a shell command, so it would run "
            "as me with my keys: " + said + ". Nothing was run. Installing "
            "bubblewrap or firejail, or running on a kernel that offers "
            "landlock, is what gives the command a sandbox again.")


def line(choice: dict) -> str:
    """What the box has, in one sentence, for a report rather than a refusal."""
    if not choice or not choice.get("proven"):
        return ("No shell confinement is available on this box: bubblewrap, "
                "landlock and firejail were each tried and none of them "
                "confined a canary.")
    rung = choice.get("rung")
    if rung == "bwrap":
        return "Shell commands are confined by bubblewrap."
    if rung == "landlock":
        return ("Shell commands are confined by a landlock wall (bubblewrap is "
                "not available here).")
    return ("Shell commands are confined by firejail (bubblewrap is not "
            "available here).")
