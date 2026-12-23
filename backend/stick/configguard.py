"""A bad config edit must not take him offline, and must not be silent.

THE GUARANTEE, in our terms: the config that last loaded cleanly is kept, and
when the next start cannot load the config at all, that one is put back so the
agent comes up, and he is told once what failed and where the file he edited
went. The restart itself is systemd's and the restart line is
_say_why_it_restarted's, so this adds only the piece we did not have.

The shape was worked out after reading another agent's crash-restart notes as
a reference for what the guarantee should be. None of their code, comments,
fixtures or names are used here: that project is AGPL-3.0 and nothing from it
may enter this tree. What is below is written against our own store, our own
loader and our own words.

THE ROLLBACK IS BOUNDED, ONCE (main 12-17). If the last-good config is itself
unloadable - the same edit broke something the snapshot does not cover, or the
snapshot is stale against a schema change - restoring it and retrying forever
turns "offline and silent" into "offline and flapping". So the restore is
attempted once per start, and a start that still fails is left to fail; the
unit's StartLimitBurst is what stops systemd retrying it for ever.

THE REJECTED FILE IS KEPT. It is the only thing he can look at to see what he
typed that broke it, and the line that tells him names where it is.
"""
import json
import os
import re
import shutil
import time

SNAPSHOT = "config.last-good.yaml"
NOTE = "config_restored.json"
REJECTED = "config.rejected-%Y%m%d-%H%M%S.yaml"


def data_dir_for(cfg_path: str) -> str:
    """Where the snapshot lives, found without loading the config.

    The config may be exactly what cannot be loaded, so this reads only
    paths.data out of it, and falls back to ./data the way the loader does.
    A relative path resolves against the working directory, which for the
    service is the install directory."""
    data = None
    try:
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        paths = raw.get("paths") or {}
        data = str(paths.get("data") or "") or None
    except Exception:       # noqa: BLE001 - an unparseable config still has
        pass                # its own text, and the line below reads that
    if not data:
        # A CONFIG THAT WILL NOT PARSE STILL SAYS WHERE ITS DATA LIVES
        # (main 12-17): a bad indent or a stray bracket is the common break,
        # and without this the snapshot is looked for in ./data, not found,
        # and the rollback never fires in the one case it exists for.
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                for line in f:
                    m = re.match(r"\s*data:\s*[\"']?([^\"'#\s]+)", line)
                    if m:
                        data = m.group(1)
                        break
        except Exception:   # noqa: BLE001
            pass
    return os.path.abspath(data or "./data")


def snapshot(cfg_path: str, data_dir: str) -> bool:
    """Keep the config that just loaded cleanly. Silent on failure: a read-only
    data dir must not stop a start."""
    try:
        os.makedirs(data_dir, exist_ok=True)
        dest = os.path.join(data_dir, SNAPSHOT)
        tmp = dest + ".tmp"
        shutil.copyfile(cfg_path, tmp)
        os.replace(tmp, dest)
        return True
    except Exception:       # noqa: BLE001
        return False


def rollback(cfg_path: str, data_dir: str, why: str) -> dict | None:
    """Put the last good config back, once, and say what was rejected.

    Returns the note it wrote, or None when there is nothing to restore -
    a first install with no snapshot must not invent one."""
    snap = os.path.join(data_dir, SNAPSHOT)
    if not os.path.isfile(snap):
        return None
    rejected = os.path.join(data_dir, time.strftime(REJECTED))
    try:
        shutil.copyfile(cfg_path, rejected)
        shutil.copyfile(snap, cfg_path)
    except Exception as e:  # noqa: BLE001 - the start is what matters
        return {"restored": False, "why": why, "error": str(e)[:160],
                "rejected": rejected, "ts": time.time()}
    note = {"restored": True, "why": str(why)[:300], "rejected": rejected,
            "snapshot": snap, "ts": time.time()}
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(os.path.join(data_dir, NOTE), "w", encoding="utf-8") as f:
            json.dump(note, f)
    except Exception:       # noqa: BLE001 - the note is a courtesy, the
        pass                # restore is the job
    return note


def take_note(data_dir: str) -> dict | None:
    """The note for the boot that follows a restore, read once."""
    path = os.path.join(data_dir, NOTE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            note = json.load(f)
        os.remove(path)
        return note if isinstance(note, dict) else None
    except Exception:       # noqa: BLE001 - no note is not an error
        return None


def line(note: dict) -> str:
    """What he is told: what would not load, that the last one is back, and
    where the file he edited was kept."""
    why = str(note.get("why") or "").strip()
    if len(why) > 160:
        why = why[:160].rstrip() + "..."
    rejected = os.path.basename(str(note.get("rejected") or "the rejected file"))
    return ("Your config didn't load (" + (why or "no reason given") + "), so "
            "I put back the last one that did and I'm running on it. What you "
            "edited is kept as " + rejected + " in the data folder.")
