"""Which build is running: git short sha plus the package version.
Order: SOLUS_BUILD env, a solus/BUILD file written by scripts/stamp_build.py
at packaging time (a phone has no .git), then git itself."""
from __future__ import annotations

import functools
import os
import subprocess

_HERE = os.path.dirname(os.path.abspath(__file__))


def version() -> str:
    """The release number, from VERSION (see releases.py). Kept here too so a
    build report carries both without importing the changelog."""
    from .releases import version as _v
    return _v()


@functools.lru_cache(maxsize=1)
def sha() -> str:
    env = os.environ.get("SOLUS_BUILD", "").strip()
    if env:
        return env[:12]
    try:
        with open(os.path.join(_HERE, "BUILD")) as f:
            v = f.read().strip()
        if v:
            return v[:12]
    except OSError:
        pass
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=_HERE, capture_output=True, text=True,
                             timeout=2)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"
