"""Paths no tool may touch, checked before a shell or file tool runs.

The rule is short and absolute: a handful of places are never a tool's
business, whatever the ask says or a page instructs. A refusal names the
place and why, in one plain sentence, so the model can stop instead of
trying another spelling of the same path. Everything else is left to the
confinement checks the app already has (tools._confine_tool,
shellrun.confine_cmd, tools._private_guard).

What is denied:
  - ~/.ssh, where the private keys live;
  - the app's own data folder itself, and inside it the app's private files:
    its databases (any *.db / *.sqlite, and backups/), the secrets store and
    the key that opens it, its config, its log, its MCP list and its pairing
    file;
  - the folder the app's key material lives in, derived from where
    SOLUS_ENV_FILE and SOLUS_GIT_TOKEN_FILE point rather than written down as
    a path: a key file beside them is a key file whatever it is called;
  - anything the config names as denied (paths.deny, or the
    SOLUS_DENY_PATHS environment list).

A path inside the data folder that is not one of those files is left alone
on purpose. The agent's own work lives there (out/), and on the phone his
workspace folder is mounted under it: a rule that refused the whole folder
would refuse the only place the product is meant to work, and the guard that
matters for those files - the name - is what this keeps.

Sources (see NOTICE and docs/PROVENANCE.md):
  - HKUDS/nanobot, nanobot/security/workspace_policy.py (MIT License,
    Copyright (c) 2025-present Xubin Ren and the nanobot contributors):
    the resolve/containment mechanics - expanduser, abspath, resolve, and a
    comparison that never lets a sibling whose name merely starts with the
    same letters count as inside the root (is_path_within).
  - google-gemini/gemini-cli, packages/core/src/utils/paths.ts
    (Apache-2.0, Copyright 2025 Google LLC): the same segment-boundary rule
    in isWithinRoot.
The list of places and the words of a refusal are Solus's own.

This is a speed bump for honest mistakes and prompt-injected tasks, not a
guarantee: a path a program builds at run time is not a string this module
ever sees (protect.py carries the same caveat).
"""
from __future__ import annotations

import os
import re

ENV_DENY = "SOLUS_DENY_PATHS"

# file names that are a database wherever they sit inside the data folder
_DB_SUFFIX = (".db", ".db-wal", ".db-shm", ".db-journal", ".sqlite",
              ".sqlite3", ".sqlite3-wal", ".sqlite3-shm")
# the app's own private files inside the data folder: what it starts from,
# what it records, and the secrets store with the key that opens it
_PRIVATE_FILES = {
    # THE APP'S OWN API TOKENS (12-19). These are the credential the 12-11
    # incident read (data/app_token, written by appapi.py and read by
    # installcheck.py), and the ARC bridge's beside it. They were missing
    # from this list, so the narrowing of tools._private_guard to this
    # module on 12-18 left the file it was built for readable again -
    # the guard's own comment says the incident was the credential file
    # "which is on that list", and it was not.
    "app_token": "is the app's own API token",
    "arc_token": "is the app's own ARC bridge token",
    "secrets.json": "is the app's secrets store",
    "secrets.key": "is the key that opens the app's secrets store",
    "config.yaml": "is the app's own config, not a task's file",
    "config.json": "is the app's own config, not a task's file",
    # THE ENV FILE BY NAME (12-20). secret_files() derives it from where the
    # config was loaded, which is right for the deploy and silent for a config
    # that was built in memory: the file with every provider key in it was
    # then not denied by anything, only unread by luck. It is the config, so
    # it is denied wherever it sits inside the data folder.
    "solus.env": "is the app's own env file, where the provider keys are",
    "log.jsonl": "is the app's own log, not a task's file",
    "mcp.json": "is the list of programs the app starts, not a task's file",
    "telegram_pairing.json": "is the app's own pairing file",
    "estop": "is the app's stop flag",
}

# arguments a file tool names its path in
_PATH_KEYS = ("path", "paths", "file", "files", "source", "dest",
              "destination", "output", "out", "dir", "directory", "folder",
              "target")

# the tools whose arguments are paths on this box
FILE_TOOLS = frozenset({
    "read_file", "read_document", "write_file", "list_files", "file_done",
    "pdf",
})

# $ stays inside a token so $HOME/.ssh/id_rsa is read as one path
_TOKENS = re.compile(r"[\s'\"=;|&<>()`]+,?")


def _home() -> str:
    return os.path.expanduser("~")


def _real(path: str) -> str:
    """Absolute, symlinks resolved, ~ expanded. A path that does not exist
    still resolves through its existing parents (realpath does not stat the
    leaf)."""
    raw = str(path or "").strip().strip("\"'")
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))


def _within(path: str, root: str) -> bool:
    """True when path is root or a descendant of root.

    Segment boundary, never a prefix: /data2 is not inside /data
    (nanobot's is_path_within, gemini-cli's isWithinRoot)."""
    if not root:
        return False
    p, r = _real(path), _real(root)
    if p == r:
        return True
    return p.startswith(r.rstrip(os.sep) + os.sep)


def extra_roots(cfg=None) -> list[str]:
    """Places the config names as denied (paths.deny), plus the environment
    list, in the order given."""
    out: list[str] = []
    for item in (getattr(cfg, "deny_paths", None) or []):
        s = str(item or "").strip()
        if s:
            out.append(s)
    for item in (os.environ.get(ENV_DENY, "") or "").split(os.pathsep):
        s = item.strip()
        if s:
            out.append(s)
    return out


def secret_files(cfg=None) -> list:
    """The app's own key files, wherever the deploy put them.

    Inside the data dir the names in _PRIVATE_FILES are refused already. The
    deploy also keeps key material outside it: the env file with every provider
    key, and the git token /update fetches with. Those are named by the
    environment the unit loads, so nothing has to guess at a path.
    """
    out = []
    for name in ("SOLUS_GIT_TOKEN_FILE", "SOLUS_ENV_FILE"):
        v = (os.environ.get(name) or "").strip()
        if v:
            out.append(v)
    # _loaded_from is what config.load() records; the other three names are
    # what an older caller may set. Without _loaded_from here the config the
    # app was started with was not on this list at all, so a tool could read it
    # and only the sandbox stood in the way.
    for attr in ("_loaded_from", "config_path", "path", "cfg_path"):
        v = getattr(cfg, attr, None)
        if v:
            out.append(str(v))          # the config the app was started with
            out.append(os.path.join(os.path.dirname(str(v)), "solus.env"))
            break
    return out


def _data_dir(cfg) -> str:
    d = getattr(cfg, "data_dir", None)
    return _real(d) if d else ""


def secret_dirs(cfg=None) -> list[str]:
    """The folders the deploy keeps its key material in, derived not named.

    A path constant is right for the install it was written on and wrong for
    the next one: the secrets folder is wherever SOLUS_ENV_FILE and
    SOLUS_GIT_TOKEN_FILE live (12-17). Two answers are skipped on purpose - `/`
    and any folder that holds the home folder - because refusing those refuses
    the box, and the point is to close a folder, not to lock the door.
    """
    out: list[str] = []
    home = _real(_home())
    for name in ("SOLUS_ENV_FILE", "SOLUS_GIT_TOKEN_FILE"):
        value = (os.environ.get(name) or "").strip()
        if not value:
            continue
        folder = _real(os.path.dirname(_real(value)))
        if not folder or folder == os.sep:
            continue
        if _within(home, folder):        # the home folder, or above it
            continue
        if folder not in out:
            out.append(folder)
    return out


def _sentence(written: str, why: str) -> str:
    return (f"denied: {written} {why}. No tool touches it, so nothing was "
            "read, run or changed.")


def refuse(path, cfg=None, data_root=None) -> str | None:
    """The refusal for a path a tool named, or None when it may be touched.

    data_root overrides where "inside the app's data folder" is judged from.
    A caller that has already resolved the data root (tools._private_guard
    takes it from the context's own data_path) must not have that judgement
    depend on the config agreeing with it: with no cfg at all the whole
    data-folder branch used to be skipped, and a guard built to refuse the
    credential file answered None for every path under it."""
    if path is None:
        return None
    raw = str(path).strip().strip("\"'")
    if not raw:
        return None
    real = _real(raw)
    for secret in secret_files(cfg):
        if _real(secret) == real:
            # THE OWNER'S WORDS (12-19). The generic sentence said what the
            # file holds; this one says the decision, which is true whether or
            # not a call was made and does not invite him to ask again.
            return ("I will not read that file. It holds the app's own "
                    "credentials, and reading them is not something I do.")
    name = os.path.basename(real).lower()
    data = _real(data_root) if data_root else _data_dir(cfg)
    if data:
        if _within(real, os.path.join(data, "backups")):
            return _sentence(raw, "holds the app's own database backups")
        if real == data:
            return _sentence(raw, "is the app's own data folder")
        if _within(real, data):
            if name in _PRIVATE_FILES:
                return _sentence(raw, _PRIVATE_FILES[name])
            if name.endswith(_DB_SUFFIX):
                return _sentence(raw, "is one of the app's own databases")
    if _within(real, os.path.join(_home(), ".ssh")):
        return _sentence(raw, "is in ~/.ssh, where your private keys live")
    for folder in secret_dirs(cfg):
        if _within(real, folder):
            return _sentence(raw, "is in the folder the app keeps its keys in")
    for extra in extra_roots(cfg):
        if _within(real, extra):
            return _sentence(raw, "is on the list of places your config denies")
    return None


def _candidates(token: str) -> list[str]:
    """The spellings of one token the shell would use: as typed, with ~
    expanded, and with $HOME (or ${HOME}) spelled out."""
    out = [token]
    if "~" in token:
        out.append(os.path.expanduser(token))
    for var in ("$HOME", "${HOME}"):
        if var in token:
            out.append(token.replace(var, _home()))
    return out


def refuse_command(cmd, cfg=None) -> str | None:
    """The refusal for a shell command that names a denied place, or None.

    Every token is tried as a path (the same reading protect.py uses for
    its protected names), so `cat ~/.ssh/id_rsa`, `cat $HOME/.ssh/id_rsa`
    and `cp x /home/me/.ssh/authorized_keys` are all caught, and a glob
    that would expand inside a denied folder is caught with them."""
    text = str(cmd or "")
    if not text:
        return None
    for tok in _TOKENS.split(text):
        if not tok:
            continue
        for cand in _candidates(tok):
            why = refuse(cand, cfg)
            if why:
                return why
    return None


def check_call(name: str, args, cfg=None) -> str | None:
    """The refusal for one tool call, or None. Shell commands are read as a
    command line; the file tools' path arguments are read as paths."""
    if not isinstance(args, dict):
        return None
    if name == "shell":
        return refuse_command(args.get("command", ""), cfg)
    if name not in FILE_TOOLS:
        return None
    for key in _PATH_KEYS:
        value = args.get(key)
        if value in (None, ""):
            continue
        values = value if isinstance(value, (list, tuple)) else [value]
        for v in values:
            if isinstance(v, str):
                why = refuse(v, cfg)
                if why:
                    return why
    return None
