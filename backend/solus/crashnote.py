"""Why the last process died, in a form the next boot can read out.

systemd restarts Solus with Restart=always and RestartSec=5, so a crash is
a five-second gap the owner never hears about: the app comes back, the
pulse is fresh, and nothing says what happened. Nine restarts in a day read
as an app that is quietly flaky, which is worse than an app that says what
broke (main 12-16).

The traceback is written by the top-level handler in __main__ while the
process is still alive, and read once at the next boot. It is a file, not a
store row, because the store may be the thing that failed.
"""
import json
import os
import time
import traceback

NAME = "last_crash.json"

#: the other half of the record: a stop the process chose, in a file because
#: the store is the thing a SIGBUS takes with it (main 12-17)
CLEAN = "last_stop.json"


def data_dir(args=None) -> str:
    """Where the store lives, from the same argv the process was given."""
    cfg_path = next((a for a in (args or []) if not a.startswith("--")),
                    "config.yaml")
    try:
        from . import config as C
        if os.path.exists(cfg_path):
            return C.load(cfg_path).data_dir
    except Exception:           # noqa: BLE001 - a note never blocks a boot
        pass
    return os.path.abspath("data")


def write(args, e) -> str:
    """Record why this process is dying. Returns the path written."""
    path = os.path.join(data_dir(args), NAME)
    note = {"ts": time.time(), "type": type(e).__name__,
            "msg": str(e)[:300],
            "tb": "".join(traceback.format_exception(
                type(e), e, e.__traceback__))[-1500:]}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)
    except Exception:           # noqa: BLE001
        pass
    return path


def read(directory: str):
    """The last crash note, or None. Never raises."""
    try:
        with open(os.path.join(directory, NAME), encoding="utf-8") as fh:
            note = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(note, dict) or not note.get("ts"):
        return None
    return note


def clear(directory: str) -> None:
    try:
        os.remove(os.path.join(directory, NAME))
    except OSError:
        pass


def write_clean(directory: str, reason: str = "shutdown") -> None:
    """Record a stop the process chose, where a broken store cannot hide it.

    The store's clean_exit flag says the same thing and is written by the
    same shutdown. This file exists because the store is exactly what a
    SIGBUS takes with it: a boot that cannot read its own database still has
    to be able to tell a deploy from a kill. Never raises."""
    path = os.path.join(directory, CLEAN)
    try:
        os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"ts": time.time(), "reason": str(reason)[:60]}, fh)
    except OSError:
        pass


def read_clean(directory: str):
    """The clean-stop marker, or None. Read once at boot, never trusted
    twice: the boot that reads it removes it."""
    try:
        with open(os.path.join(directory, CLEAN), encoding="utf-8") as fh:
            note = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(note, dict) or not note.get("ts"):
        return None
    return note


def clear_clean(directory: str) -> None:
    try:
        os.remove(os.path.join(directory, CLEAN))
    except OSError:
        pass


def line(note: dict, restarts_in_hour: int = 0) -> str:
    """One sentence: what broke, and that it was ours.

    Same rule as the worker's crash sentence: an exception out of our own
    code is a fault in Solus, and it must not read as the owner's fault or
    as a thing to retry."""
    name = str(note.get("type") or "an error")
    msg = " ".join(str(note.get("msg") or "").split())[:160]
    said = (f"I restarted because something inside me broke: {name}"
            + (f" ({msg})" if msg else "") +
            ". That is a fault in Solus, not in anything you asked for.")
    if restarts_in_hour >= 3:
        said += (f" That is {restarts_in_hour} restarts in the last hour, "
                 f"so something is wrong with me rather than with the box.")
    return said
