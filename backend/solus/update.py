"""Updating a box that was installed by the installer, from a chat command.

An upgrade is the same install command again, which means a shell on the box
and a GitHub token in the environment. That is fine when he is sitting at the
box and useless when the box is a VPS and he is not.

So: `/update` says what is installed, what the box would run to update itself,
and whether it can; `/update now` puts that exact command behind an approval
card and, once he says yes, runs it in the background and reports the result.
The card quotes the command, not a summary of it.

Nothing here pulls anything itself. The installer already knows how to fetch,
preflight the migration on a copy, record what it replaces and restart; a second
implementation of that would be a second way to lose his data.

A box that was not installed by the installer has no `/opt/solus` and no
installer to run, so it says that plainly instead of pretending to update.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

TOKEN_ENV = "SOLUS_GIT_TOKEN"


def prefix_of() -> str:
    """Where this install lives: the setting, or the checkout around this file."""
    p = (os.environ.get("SOLUS_PREFIX") or "").strip()
    if p:
        return p
    here = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))       # backend/solus/.. -> the checkout
    return here


def token_path() -> str:
    return (os.environ.get("SOLUS_GIT_TOKEN_FILE") or "").strip()


def _git(prefix: str, *args: str) -> tuple:
    try:
        p = subprocess.run(["git", "-C", prefix] + list(args),
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return p.returncode, (p.stdout or "").strip() or (p.stderr or "").strip()


def _privilege(installer: str) -> dict:
    """How an update gets root, or why it cannot.

    The installer needs root. The service runs as a normal user, so either the
    process already is root, or there is a sudo rule for exactly this command
    (the installer writes one). `sudo -n` never prompts: a missing rule fails at
    once instead of leaving a card that cannot work.
    """
    if os.geteuid() == 0:
        return {"how": "root", "argv": [], "why": ""}
    sudo = shutil.which("sudo")
    if not sudo:
        return {"how": "", "argv": [],
                "why": ("the installer needs root, and sudo is not on this "
                        "box, so this account cannot run it")}
    try:
        probe = subprocess.run(
            [sudo, "-n", "-l", "bash", installer, "--upgrade"],
            capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        probe = None
    if probe is None or probe.returncode != 0:
        return {"how": "", "argv": [],
                "why": ("the installer needs root, and this account has no "
                        "sudo rule for it: run the installer once to add "
                        "/etc/sudoers.d/solus-update, or update from a shell "
                        "on the box")}
    return {"how": "sudo", "argv": [sudo, "-n"], "why": ""}


def state(prefix: str = "") -> dict:
    """What is installed, and can this box update itself at all?"""
    prefix = prefix or prefix_of()
    installer = os.path.join(prefix, "deploy", "install.sh")
    out = {"prefix": prefix, "installer": installer, "managed": False,
           "revision": "", "branch": "", "why": "", "can_run": False,
           "command": ""}
    if not os.path.isdir(prefix):
        out["why"] = f"there is no install at {prefix}"
        return out
    if not os.path.isdir(os.path.join(prefix, ".git")):
        out["why"] = (f"{prefix} is not a git checkout, so this box was not "
                      "installed by the installer and has nothing to update "
                      "from")
        return out
    if not os.path.exists(installer):
        out["why"] = (f"{prefix} has no deploy/install.sh, so the upgrade has "
                      "nothing to run")
        return out
    out["managed"] = True
    rc, rev = _git(prefix, "rev-parse", "--short", "HEAD")
    out["revision"] = rev if rc == 0 else ""
    rc, br = _git(prefix, "rev-parse", "--abbrev-ref", "HEAD")
    # A DETACHED CHECKOUT IS NOT ON A BRANCH CALLED "HEAD" (12-19). A pinned
    # deploy lands detached at a commit, and `--abbrev-ref HEAD` answers "HEAD"
    # there - reporting that as the branch name would put a word in a report
    # that is not a branch and cannot be fetched. Empty says what is true: this
    # box is on a commit, not on a branch.
    out["branch"] = br if rc == 0 and br != "HEAD" else ""
    priv = _privilege(installer)
    out["privilege"] = priv["how"]
    out["command"] = " ".join(priv["argv"] + ["bash", installer, "--upgrade"])
    # a token is what makes an unattended fetch possible: the clone's remote is
    # plain https, so without one the fetch waits for a password that never
    # comes
    if not priv["how"]:
        # said first, because a card that cannot work is worse than no card
        out["why"] = priv["why"]
        return out
    if os.environ.get(TOKEN_ENV) or (token_path() and os.path.exists(token_path())):
        out["can_run"] = True
    else:
        out["why"] = (f"no GitHub token on the box ({TOKEN_ENV} is not set and "
                      f"there is no {token_path() or 'token file'}), so the "
                      "fetch would wait for a password")
    return out


def report(st: dict) -> str:
    """What `/update` answers with. One message, no tool calls."""
    if not st["managed"]:
        return "This box cannot update itself: " + st["why"] + "."
    lines = [f"Installed: {st['revision']} on {st['branch']} in {st['prefix']}."]
    if st["can_run"]:
        lines.append("An update runs exactly this:")
        lines.append(st["command"])
        lines.append("Say `/update now` and I will show it for approval first. "
                     "It fetches the branch, runs the migration on a copy "
                     "before touching anything, records what it replaced, and "
                     "restarts. Your data and config are not touched.")
    else:
        lines.append("I cannot update this box yet: " + st["why"] + ".")
    return "\n".join(lines)


def _revision(prefix: str = "") -> str:
    """The checkout's short HEAD, or "" when it cannot be read.

    Read directly rather than through state(): state() probes the sudo rule
    (a subprocess with a 20s timeout), and this is asked once before and once
    after the installer runs."""
    rc, rev = _git(prefix or prefix_of(), "rev-parse", "--short", "HEAD")
    return rev if rc == 0 else ""


def run(prefix: str = "", branch: str = "", timeout: float = 1800.0) -> dict:
    """Run the installer's own upgrade. Returns {ok, rc, tail, seconds}."""
    st = state(prefix)
    if not st["managed"]:
        return {"ok": False, "rc": -1, "tail": st["why"], "seconds": 0.0}
    if not st["can_run"]:
        return {"ok": False, "rc": -1, "tail": st["why"], "refused": True,
                "seconds": 0.0}
    env = dict(os.environ)
    if branch:
        env["SOLUS_BRANCH"] = branch
    priv = _privilege(st["installer"])
    if not priv["how"]:
        # refused before anything starts: a half-run upgrade is worse than a
        # refusal, and the installer would stop at its own root check anyway
        return {"ok": False, "rc": -1, "tail": priv["why"], "refused": True,
                "seconds": 0.0}
    started = time.time()
    try:
        p = subprocess.run(priv["argv"] + ["bash", st["installer"], "--upgrade"],
                           env=env, capture_output=True, text=True,
                           timeout=timeout)
        out = (p.stdout or "") + (p.stderr or "")
        rc = p.returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        out, rc = f"{type(e).__name__}: {e}", -1
    tail = "\n".join([ln for ln in out.strip().splitlines() if ln.strip()][-12:])
    # WHAT THE BOX IS ON NOW, MEASURED (12-19). The exit code says the
    # installer finished; it does not say the checkout moved. Reading HEAD
    # before and after is what lets the sentence name a change it saw rather
    # than one it assumed.
    return {"ok": rc == 0, "rc": rc, "tail": tail,
            "seconds": round(time.time() - started, 1),
            "before": str(st.get("revision") or ""),
            "after": _revision(prefix or st["prefix"])}


def summary(result: dict, prefix: str = "") -> str:
    """What he hears after the update ran.

    "UPDATED" PRINTS ONLY WHERE THE CHANGE WAS SEEN (12-19). This read the
    revision after the run and said "Updated. Now on <that revision>", which
    is true only if the revision moved - an installer that exits 0 with the
    checkout where it was (nothing new to fetch, an upgrade that failed after
    its preflight, a prefix this process cannot see) got the same sentence as
    a real update. When the revision could not be read at all it said "the
    new revision", which claims a version it never saw. Now the before and
    after are compared: a moved revision says what it moved to, an unmoved one
    says it did not move, and an unreadable one says it cannot say which
    version is installed."""
    if result.get("ok"):
        before = str(result.get("before") or "")
        after = str(result.get("after") or "")
        secs = result.get("seconds")
        if not after:
            return ("The upgrade ran and exited cleanly, but I cannot read the "
                    "revision it left, so I will not tell you which one is "
                    "installed. `/update` will say what is on disk.")
        if before and before == after:
            return ("The upgrade ran and the revision did not move: the box is "
                    f"still on {after} ({secs}s). If you expected a new "
                    "version, the fetch found none.")
        if not before:
            return (f"The upgrade ran and the box is now on {after} ({secs}s). "
                    "I could not read the revision before it ran, so I cannot "
                    "tell you what it replaced.")
        return (f"Updated. Now on {after}, from {before} ({secs}s). The "
                "previous version is recorded, so a rollback is one command "
                "if this one misbehaves.")
    if result.get("refused"):
        return "Not updating, and nothing was changed: " + result.get("tail", "")
    return ("The update did not finish, so nothing was replaced: "
            + (result.get("tail") or "no output")[-600:])


def main(args: list, as_json: bool = False) -> int:
    # solus-ctl hands the config path along like every other mode: it is not
    # a subcommand, so it is dropped rather than read as one
    args = [a for a in args if not str(a).endswith((".yaml", ".yml"))]
    what = (args[0] if args else "").lower()
    if what in ("", "check", "status"):
        st = state()
        print(json.dumps(st, indent=2) if as_json else report(st))
        return 0 if st["managed"] else 1
    if what in ("now", "apply", "run"):
        result = run()
        print(json.dumps(result, indent=2) if as_json else summary(result))
        return 0 if result.get("ok") else 1
    print("usage: python -m solus --update [check|now]", file=sys.stderr)
    return 2
