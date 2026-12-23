"""Write stick/BUILD with the current git short sha. Run before packaging
the Python into the app, so /v1/health can say which build is on the phone.
No .git (a source archive): falls back to GITHUB_SHA or STICK_BUILD, and
exits non-zero rather than writing nothing."""
import os
import subprocess
import sys

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sha = ""
try:
    sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"],
                                  cwd=root, text=True,
                                  stderr=subprocess.DEVNULL).strip()
except (OSError, subprocess.CalledProcessError):
    pass
if not sha:
    sha = (os.environ.get("STICK_BUILD") or os.environ.get("GITHUB_SHA")
           or "").strip()[:7]
if not sha:
    sys.exit("stamp_build: no git sha and no GITHUB_SHA/STICK_BUILD")
with open(os.path.join(root, "stick", "BUILD"), "w") as f:
    f.write(sha + "\n")
print("stamped", sha)
