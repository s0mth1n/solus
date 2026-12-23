"""One hardened git invocation for every module that commits unattended.

#184: the codebase decided that a repository's own hooks must not run while
an agent commits - a hook executes with the agent's privileges, which is
exactly the code the sandbox work exists to keep out - and then applied that
decision to one of the three modules that commit. `worktree._git` passed
`-c core.hooksPath=/dev/null` and a no-prompt environment; `fixbatch` and
`vault` did neither.

So the flags and the environment live here, once, and the modules that run
git ask for them by name. A reader can see what "hardened" means without
reading three implementations that disagree.
"""
from __future__ import annotations

import os

#: a repo's hooks are code from the repo, and it does not run for us
HARDENED = ("-c", "core.hooksPath=/dev/null")

#: no prompt can block an unattended commit, and no system config decides
#: what the call does
NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_ASKPASS": "/bin/true"}


def env() -> dict:
    """The environment for an unattended git call."""
    got = dict(os.environ)
    got.update(NO_PROMPT)
    return got


def argv(args, prefix=(), hooks_off: bool = True) -> list:
    """`git [-C dir] [-c core.hooksPath=/dev/null] <args>`.

    hooks_off=False is for the one caller that asks git a question about the
    repo rather than acting on it; nothing that commits passes it.
    """
    out = ["git"]
    out += list(prefix)
    if hooks_off:
        out += list(HARDENED)
    out += [str(a) for a in args]
    return out
