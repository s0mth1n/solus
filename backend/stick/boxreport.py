"""One screen: is the box fine, and where is it not?

Every earlier row answers one question - health, the disk guard, memory
pressure, the backup, the stores' bounds, the keys, the version. This asks
them all once and prints one line each, so "how is the box" is one command
and not six.

    python -m stick --status <config>     or: solus-ctl report

Each section is independent: one that cannot answer says so in its own line
and does not take the others down with it. The exit code is 1 when any
section is bad, 0 when all are fine, and 2 when the config will not load.
"""
from __future__ import annotations

from . import (backupcheck, budget, diskguard, health, mempressure,
               releases, shellrun)


def _safe(fn, label: str) -> dict:
    try:
        return fn()
    except Exception as e:      # noqa: BLE001
        return {"ok": False, "line": f"{label}: cannot be read "
                                     f"({type(e).__name__}: {str(e)[:80]})"}


def collect(cfg_path: str) -> dict:
    """Every section, each one independent of the others."""
    from . import config as config_mod
    cfg = config_mod.load(cfg_path)
    out = {"sections": [], "ok": True, "version": releases.version()}

    def add(name: str, section: dict) -> None:
        out["sections"].append({"name": name, **section})
        if not section.get("ok", True):
            out["ok"] = False

    def _health():
        h = health.health(cfg_path, probe_telegram=False)
        return {"ok": h["ok"], "line": health.render(h).splitlines()[0]
                if h["ok"] else "health: " + "; ".join(h["problems"])}

    def _sandbox():
        # his VPS runs shell commands unsandboxed today. The operator should
        # read that here, in the one place he looks, and not find out from a
        # command that got out.
        st = shellrun.sandbox_state()
        if st.get("state") == "passed":
            return {"ok": True,
                    "line": "sandbox: shell commands are confined ("
                            + str(st.get("launcher") or "bubblewrap") + ")"}
        why = shellrun.sandbox_reason()
        req = shellrun.require_sandbox_state()
        if req.get("state") == "cannot_tell":
            # the box cannot say no in a file nobody can read, so this is the
            # strict answer - and the line says which file and why, rather
            # than naming a variable that was never set (main 12-16)
            tail = (str(req.get("reason") or "") + ", so a shell command is "
                    "refused rather than run unconfined")
        elif req.get("state") == "required":
            tail = ("and this box requires confinement, so a shell command is "
                    "refused rather than run unconfined")
        else:
            tail = ("so a shell command runs with limits only, not confined: "
                    "it can reach anything this user can")
        return {"ok": False, "line": f"sandbox: NOT in force ({why}), {tail}"}

    def _shell():
        # which identity a shell command runs as, and whether that identity
        # can read what holds the keys. A box where it runs as the key-holding
        # user says so here rather than leaving him to find out.
        ident = shellrun.shell_identity(cfg.data_dir, cfg_path)
        line = f"shell: runs as {ident['effective']}"
        if not shellrun.workspace_ready():
            # the default folder is an Android path: a Linux box that was never
            # given one has nowhere a command may write, and that must be said
            line += (f" (no workspace folder: {shellrun.workspace_root()} is "
                     "not there, so a command has nowhere to write)")
        if ident["runs_as_shell_user"]:
            return {"ok": True, "line": line}
        # THE CHECK ASKS THE SERVICE, NOT ITSELF (main 12-18). This process is
        # started without the unit's AmbientCapabilities, so "can I drop?" is
        # the wrong question here: it said BAD shell all day on a box whose
        # service held both caps and whose shell was running commands as the
        # shell user. What matters is the process that runs the commands.
        if not ident["can_drop"]:
            import os as _os
            held = shellrun.service_holds_caps(
                _os.path.join(cfg.data_dir, "solus.pid"))
            if held:
                return {"ok": True, "line": line + (
                    f" (this check runs in its own process, which the unit's "
                    f"capabilities do not reach; the running service holds "
                    f"CAP_SETUID and CAP_SETGID and drops to {ident['user']})")}
        return {"ok": False, "line": line + "; " + ident["why"]}

    def _update():
        # can this box update itself, and if not, why not: the operator should
        # read it here rather than find out when /update refuses
        from . import update as _update_mod
        st = _update_mod.state()
        if not st["managed"]:
            return {"ok": False, "line": "update: this box cannot update "
                    "itself: " + st["why"]}
        if st["can_run"]:
            return {"ok": True, "line": f"update: can ({st['revision']} on "
                    f"{st['branch']}, runs {st['command']})"}
        return {"ok": False, "line": f"update: cannot at {st['revision']}: "
                + st["why"]}

    def _disk():
        m = diskguard.measure(cfg.data_dir)
        pct = int(getattr(cfg, "disk_warn_percent", 85))
        return {"ok": not diskguard.over(m, pct),
                "line": diskguard.line(m, pct)}

    def _memory():
        m = mempressure.measure()
        st = mempressure.decide(m, int(getattr(cfg, "mem_pause_percent", 85)),
                                int(getattr(cfg, "mem_resume_percent", 70)),
                                mempressure.OK)
        return {"ok": st != mempressure.PAUSED,
                "line": mempressure.line(st, m, [],
                                         int(getattr(cfg, "mem_pause_percent",
                                                     85)),
                                         int(getattr(cfg, "mem_resume_percent",
                                                     70)))}

    def _backup():
        r = backupcheck.verify(cfg.data_dir)
        return {"ok": r["ok"], "line": backupcheck.line(r)}

    def _budget():
        from .store import Store
        # READ-ONLY (12-18, recut 12-19): a report is an inspection, and an
        # inspection that opens the store for writing takes the live agent's
        # WAL. read_only opens mode=ro and does none of the boot work that
        # writes.
        store = Store(cfg.data_dir, read_only=True)
        try:
            lines = budget.report(store, cfg.data_dir)
        finally:
            store.close()
        worst = [ln for ln in lines if ln.startswith("process:")]
        return {"ok": True, "line": (worst[0] if worst else lines[0])}

    add("health", _safe(_health, "health"))
    add("sandbox", _safe(_sandbox, "sandbox"))
    add("shell", _safe(_shell, "shell"))
    add("update", _safe(_update, "update"))
    add("disk", _safe(_disk, "disk"))
    add("memory", _safe(_memory, "memory"))
    add("backup", _safe(_backup, "backup"))
    add("budget", _safe(_budget, "budget"))
    return out


def render(r: dict) -> str:
    # "ALL FINE" CLAIMED THE WHOLE BOX FROM A LIST OF CHECKS (main 12-16).
    # The header now names its scope: these checks are ok, not the box is.
    lines = [f"solus {r['version']}: "
             + ("every check below is ok" if r["ok"]
                else "something is wrong")]
    for s in r["sections"]:
        mark = "ok  " if s.get("ok", True) else "BAD "
        lines.append(f"  [{mark}] {s['line']}")
    return "\n".join(lines)


def main(cfg_path: str, as_json: bool = False) -> int:
    import json
    try:
        r = collect(cfg_path)
    except Exception as e:      # noqa: BLE001
        print(f"status: config: {type(e).__name__}: {str(e)[:160]}")
        return 2
    if as_json:
        print(json.dumps(r, indent=2))
    else:
        print(render(r))
    return 0 if r["ok"] else 1
