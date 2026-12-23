#!/usr/bin/env python3
"""Run the README's own steps for real, time each one, and say plainly what
could not run here.

    python3 scripts/quickstart.py            # the transcript
    python3 scripts/quickstart.py --json     # the same, for a test

Steps, in the order the README gives them:

  1 install   the real deploy/install.sh into a temp root (no systemd, no
              packages, no system user: those need a host)
  2 health    python -m stick --health on the config that install wrote
  3 answer    python -m stick --smoke: a real process, a message in, a reply
              out. The model is a local stub, because there is no key here,
              and the step says so rather than implying a real model call
  4 failures  the five things a fresh box actually hits, reproduced, each
              with the line it prints and the fix

Every step is timed with a monotonic clock. The total is the time to the
first useful answer, not the sum of everything that could be measured.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "backend")
INSTALL = os.path.join(ROOT, "deploy", "install.sh")
PY = sys.executable

CONFIG = """\
deployment: "quickstart (temp root)"
telegram:
  enabled: true
  token_env: STICK_TG_TOKEN
  allowed_users: [{owner}]
  unknown_senders: silent
services:
  app_api: false
providers:
  - name: openrouter-free
    base_url: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY
    model: openrouter/free
    keyless: true
paths:
  data: {data}
"""


def _run(cmd, *, env=None, cwd=None, timeout=180):
    t0 = time.monotonic()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, **(env or {})},
                       cwd=cwd or BACKEND)
    return r, round(time.monotonic() - t0, 2)


def _ok(name: str, secs: float, detail: str) -> dict:
    return {"step": name, "state": "ok", "seconds": secs, "detail": detail}


def _skip(name: str, why: str) -> dict:
    return {"step": name, "state": "not executed", "seconds": None,
            "detail": why}


def _fail(name: str, secs: float, detail: str) -> dict:
    return {"step": name, "state": "failed", "seconds": secs,
            "detail": detail}


# ---------------------------------------------------------------- the steps
def step_install(tmp: str) -> dict:
    """The real script, into a temp root. What needs a host is marked."""
    root = os.path.join(tmp, "root")
    # no init system here: a stand-in records the systemctl calls the install
    # makes, so "enable" and "restart" are evidence rather than assumed
    fakebin = os.path.join(tmp, "fakebin")
    os.makedirs(fakebin, exist_ok=True)
    sclog = os.path.join(tmp, "systemctl.log")
    open(os.path.join(fakebin, "systemctl"), "w").write(
        f"#!/bin/sh\necho \"$@\" >> {sclog}\nexit 0\n")
    open(os.path.join(fakebin, "runuser"), "w").write(
        '#!/bin/sh\nshift 2\nexec "$@"\n')
    for f in ("systemctl", "runuser"):
        os.chmod(os.path.join(fakebin, f), 0o755)
    env = {"STICK_ROOT": root, "STICK_TEST_FAST": "1",
           "PATH": fakebin + os.pathsep + os.environ.get("PATH", ""),
           "STICK_TG_TOKEN": "123456:quickstart-not-a-real-token",
           "STICK_TG_USER_ID": "424242",
           "STICK_REPO": os.path.join(tmp, "origin.git"),
           "STICK_BRANCH": "main",
           "STICK_GIT_TOKEN": ""}
    # a local origin shaped like the repo, so the clone step is real
    src = os.path.join(tmp, "src")
    if not os.path.isdir(os.path.join(tmp, "origin.git")):
        os.makedirs(os.path.join(src, "backend"), exist_ok=True)
        os.makedirs(os.path.join(src, "deploy"), exist_ok=True)
        for rel in ("backend/requirements.txt", "backend/config.example.yaml",
                    "deploy/stick.service", "deploy/stick.logrotate"):
            s = os.path.join(ROOT, rel)
            d = os.path.join(src, rel)
            if os.path.exists(s):
                shutil.copy2(s, d)
            else:
                open(d, "w").close()
        for cmd in (["git", "init", "-q", "-b", "main", src],
                    ["git", "-C", src, "add", "-A"]):
            subprocess.run(cmd, check=True, capture_output=True)
        subprocess.run(["git", "-C", src, "-c", "user.email=a@b",
                        "-c", "user.name=a", "commit", "-qm", "one"],
                       check=True, capture_output=True)
        subprocess.run(["git", "clone", "-q", "--bare", src,
                        os.path.join(tmp, "origin.git")], check=True,
                       capture_output=True)
    r, secs = _run(["bash", INSTALL], env=env)
    cfg = os.path.join(root, "etc", "stick", "config.yaml")
    if r.returncode != 0:
        # THE INSTALLER'S OWN WORDS REACH THE PERSON, NOT AN EMPTY STRING
        # (main 12-16). A failure here used to print nothing at all: the
        # detail was the last 600 characters of two empty streams, so a
        # documented first run failed at step 7 of 9 in silence and nobody
        # could see why. Both streams, the exit code and where the half-made
        # root is, so the evidence survives the temp dir being removed.
        said = ((r.stdout or "") + (r.stderr or "")).strip()
        detail = (f"exit {r.returncode}; the installer said:\n"
                  + (said[-1500:] if said else
                     "(it printed nothing at all, which is itself the bug)"))
        detail += (f"\nthe half-made root was {root} (kept for this run, "
                   "removed with the temp dir)")
        return _fail("install", secs, detail)
    calls = ""
    try:
        calls = " ".join(open(sclog).read().split())
    except OSError:
        pass
    out = _ok("install", secs, f"unit, config and data dir under {root}")
    out["config"] = cfg
    out["root"] = root
    out["systemctl"] = calls
    out["note"] = ("the real script into a temp root; packages and the "
                   "system user need a host, and this box has no init, so "
                   "systemctl is a stand-in that recorded: "
                   + (calls or "nothing"))
    return out


def step_health(config: str, data: str) -> dict:
    r, secs = _run([PY, "-m", "stick", "--health", config],
                   env={"STICK_TG_TOKEN": "123456:quickstart-not-a-real-token",
                        "OPENROUTER_API_KEY": ""})
    text = (r.stdout or r.stderr).strip()
    if "status:" not in text:
        return _fail("health", secs, text[-600:])
    return _ok("health", secs, text.splitlines()[0] if text else "")


def step_answer() -> dict:
    r, secs = _run([PY, "-m", "stick", "--smoke"], timeout=180)
    text = (r.stdout or "") + (r.stderr or "")
    reply = ""
    for line in text.splitlines():
        if line.startswith("reply:"):
            reply = line.split(":", 1)[1].strip()
    if r.returncode != 0 or not reply:
        return _fail("answer", secs, text[-800:])
    out = _ok("answer", secs, reply)
    out["note"] = ("a real process with a message in and a reply out; the "
                   "model is a local stub, because this box has no model key")
    out["model"] = "mocked"
    return out


def step_failures(tmp: str) -> dict:
    """The five a fresh box hits, reproduced, each with its fix."""
    cases = []

    # 1. no model key
    data = os.path.join(tmp, "f-nokey")
    os.makedirs(os.path.join(data, "backups"), exist_ok=True)
    cfg = os.path.join(tmp, "f-nokey.yaml")
    # a provider that needs a key, with none in the environment
    open(cfg, "w").write(CONFIG.format(owner=424242, data=data)
                         .replace("    keyless: true\n", ""))
    r, _s = _run([PY, "-m", "stick", "--health", cfg],
                 env={"STICK_TG_TOKEN": "1:x", "OPENROUTER_API_KEY": ""})
    line = next((ln for ln in r.stdout.splitlines()
                 if ln.startswith("problem:") and "provider" in ln), "")
    cases.append({"case": "no model key", "prints": line.strip(),
                  "fix": "put a provider key in /etc/stick/stick.env and "
                         "restart: the free tiers need an account each"})

    # 2. no bot token
    cfg2 = os.path.join(tmp, "f-notoken.yaml")
    open(cfg2, "w").write(CONFIG.format(owner=424242, data=data))
    r, _s = _run([PY, "-m", "stick", "--check", cfg2],
                 env={"STICK_TG_TOKEN": ""})
    line = next((ln for ln in (r.stdout + r.stderr).splitlines()
                 if "STICK_TG_TOKEN" in ln or "token" in ln.lower()), "")
    cases.append({"case": "no bot token", "prints": line.strip(),
                  "fix": "set STICK_TG_TOKEN (BotFather) in "
                         "/etc/stick/stick.env"})

    # 3. a second process against the same data dir
    import fcntl
    d2 = os.path.join(tmp, "f-lock")
    os.makedirs(os.path.join(d2, "backups"), exist_ok=True)
    cfg3 = os.path.join(tmp, "f-lock.yaml")
    open(cfg3, "w").write(CONFIG.format(owner=424242, data=d2))
    lock = open(os.path.join(d2, "stick.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    r, _s = _run([PY, "-m", "stick", cfg3], timeout=60,
                 env={"STICK_TG_TOKEN": "1:x", "OPENROUTER_API_KEY": ""})
    lock.close()
    line = next((ln for ln in (r.stdout + r.stderr).splitlines()
                 if "already holds" in ln), "")
    cases.append({"case": "a second instance on the same data dir",
                  "prints": line.strip(),
                  "fix": "one process per data dir: stop the other one "
                         "(`sudo systemctl stop solus`)"})

    # 4. the app api port taken by something else
    d4 = os.path.join(tmp, "f-port")
    os.makedirs(os.path.join(d4, "backups"), exist_ok=True)
    # a port that is free right now, so the case is the same on every run
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    cfg4 = os.path.join(tmp, "f-port.yaml")
    open(cfg4, "w").write(
        CONFIG.format(owner=424242, data=d4)
        .replace("  app_api: false",
                 f"  app_api: true\n  app_port: {port}"))
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        bound = True
    except OSError:
        bound = False
    if bound:
        r, _s = _run([PY, "-m", "stick", "--health", cfg4],
                     env={"STICK_TG_TOKEN": "1:x", "OPENROUTER_API_KEY": ""})
        line = next((ln for ln in r.stdout.splitlines()
                     if ln.startswith("channel:")), "")
    else:
        line = f"(port {port} was already in use by another process)"
    srv.close()
    cases.append({"case": "the app api port already in use",
                  "prints": line.strip(),
                  "fix": "change app_port in the config, or stop whatever "
                         "holds it. Health only connects, so a foreign "
                         "listener on that port looks like your own"})

    # 5. a box too small for a browser
    sys.path.insert(0, BACKEND)
    from stick.browser import contexts_budget
    small = contexts_budget(512, 0)
    big = contexts_budget(2048, 0)
    cases.append({"case": "a box too small for the browser",
                  "prints": f"contexts_budget(512 MB) = {small}, "
                            f"(2048 MB) = {big}",
                  "fix": "browser jobs decline cleanly on a small host; "
                         "do the job without page interaction"})
    return {"step": "failures", "state": "ok", "seconds": None,
            "cases": cases}


# --------------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    t_start = time.monotonic()
    tmp = tempfile.mkdtemp(prefix="quickstart-")
    steps = []
    try:
        inst = step_install(tmp)
        steps.append(inst)
        if inst["state"] != "ok":
            return _report(steps, t_start, a.json)
        health = step_health(inst["config"], inst["root"])
        steps.append(health)
        answer = step_answer()
        steps.append(answer)
        steps.append(step_failures(tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return _report(steps, t_start, a.json)


def _report(steps, t_start, as_json) -> int:
    total = round(time.monotonic() - t_start, 2)
    first = None
    for s in steps:
        if s["step"] in ("install", "health", "answer") and s["seconds"]:
            first = round((first or 0) + s["seconds"], 2)
    if as_json:
        print(json.dumps({"steps": steps, "total_s": total,
                          "to_first_answer_s": first}, indent=2))
        return 0 if all(s["state"] != "failed" for s in steps) else 1
    for s in steps:
        if s["step"] == "failures":
            print("\nfailures a fresh box hits, reproduced:")
            for c in s["cases"]:
                print(f"  - {c['case']}")
                print(f"      prints: {c['prints'] or '(nothing)'}")
                print(f"      fix:    {c['fix']}")
            continue
        secs = f"{s['seconds']:>6.2f}s" if s["seconds"] is not None else "   -  "
        print(f"[{s['state']:<13}] {s['step']:<8} {secs}  {s['detail']}")
        if s.get("note"):
            print(f"                note: {s['note']}")
    print(f"\ntotal {total:.2f}s, first useful answer {first:.2f}s")
    return 0 if all(s["state"] != "failed" for s in steps) else 1


if __name__ == "__main__":
    sys.exit(main())
