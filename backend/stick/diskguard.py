"""The box filling up: measure the data dir, say what is growing, and say
what can be reclaimed. It never deletes anything.

The budget rules (budget.py) keep every store bounded, so the data dir should
not grow without limit. This is the guard for when it does anyway: a database
that outgrew its rule, a pile of backups, an archive someone turned on, a log
that escaped rotation.

`measure()` is the whole file system view, by category, from real stat calls.
`line()` is the one line he reads. `reclaimable()` says what can go without
losing anything he would miss, and what cannot.
"""
from __future__ import annotations

import os
import shutil

KV_STATE = "diskguard_state"        # "over" | "under"
KV_BOOT_SAID = "diskguard_boot_said"  # the threshold a boot line was sent for

# the categories, in the order they are reported
PARTS = ("database", "backups", "archive", "logs", "out", "other")


def _mb(n) -> int:
    return int((n or 0) // (1024 * 1024))


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _tree(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            total += _size(os.path.join(root, f))
    return total


def measure(data_dir: str) -> dict:
    """The data dir by category, and the filesystem under it.

    {ok, total_mb, free_mb, used_percent, parts: {name: mb}, biggest}
    `ok` is False when the filesystem cannot be read: a check that cannot
    measure says so instead of reporting healthy.
    """
    out = {"ok": False, "total_mb": 0, "free_mb": None, "used_percent": None,
           "parts": {p: 0 for p in PARTS}, "biggest": "", "error": ""}
    try:
        du = shutil.disk_usage(data_dir)
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out["ok"] = True
    out["free_mb"] = _mb(du.free)
    out["used_percent"] = round(100.0 * du.used / du.total, 1) if du.total \
        else None
    parts = out["parts"]
    parts["database"] = _mb(_size(os.path.join(data_dir, "solus.db"))
                            + _size(os.path.join(data_dir, "solus.db-wal"))
                            + _size(os.path.join(data_dir, "solus.db-shm")))
    parts["backups"] = _mb(_tree(os.path.join(data_dir, "backups")))
    parts["out"] = _mb(_tree(os.path.join(data_dir, "out")))
    parts["logs"] = _mb(_size(os.path.join(data_dir, "log.jsonl"))
                        + _size(os.path.join(data_dir, "log.jsonl.1")))
    # the archive: the chat history table's file is the database, so what is
    # counted here is an exported archive if one exists
    parts["archive"] = _mb(_tree(os.path.join(data_dir, "archive")))
    everything = _tree(data_dir)
    known = sum(parts[p] for p in PARTS if p != "other") * 1024 * 1024
    parts["other"] = max(0, _mb(everything - known))
    out["total_mb"] = _mb(everything)
    if parts:
        out["biggest"] = max(parts, key=lambda k: parts[k])
    return out


def over(m: dict, warn_percent: int) -> bool:
    """Over the threshold he set, by percent of the filesystem."""
    if not m.get("ok") or m.get("used_percent") is None:
        return False
    return float(m["used_percent"]) >= float(warn_percent)


def reclaimable(m: dict) -> list[dict]:
    """What can go, and what it costs him. Nothing here deletes: this is what
    he would be told he can do."""
    p = m.get("parts", {})
    rows = []
    if p.get("backups", 0):
        rows.append({"what": "old backups", "mb": p["backups"], "safe": True,
                     "how": "keep the newest two and delete the rest from "
                            "data/backups: the budget keeps what it can, and "
                            "a backup older than the last good restore is "
                            "not worth the space"})
    if p.get("out", 0):
        rows.append({"what": "job output files", "mb": p["out"], "safe": True,
                     "how": "data/out is job output the budget already ages "
                            "out at 14 days; anything older can go"})
    if p.get("logs", 0):
        rows.append({"what": "rotated logs", "mb": p["logs"], "safe": True,
                     "how": "log.jsonl.1 can go; the journal rotates itself"})
    if p.get("archive", 0):
        rows.append({"what": "an exported archive", "mb": p["archive"],
                     "safe": False,
                     "how": "data/archive holds an export, not live state: it "
                            "can go, but only he can say it is not wanted"})
    if p.get("database", 0):
        rows.append({"what": "the database", "mb": p["database"],
                     "safe": False,
                     "how": "the database is his memory: the budget rules "
                            "already prune it, and nothing else may"})
    return rows


def line(m: dict, warn_percent: int = 85) -> str:
    """The one line he reads. It says what is big, what can go, and what
    cannot."""
    if not m.get("ok"):
        why = m.get("error") or "no reading"
        return (f"disk: cannot measure the data dir ({why}), so this is not "
                f"a healthy reading")
    p = m["parts"]
    bits = ", ".join(f"{k} {p[k]} MB" for k in PARTS if p[k])
    safe = [r for r in reclaimable(m) if r["safe"]]
    keep = [r for r in reclaimable(m) if not r["safe"]]
    text = (f"disk: {m['used_percent']}% used, {m['free_mb']} MB free, data "
            f"dir {m['total_mb']} MB ({bits})")
    if safe:
        text += (" - can go: " + "; ".join(f"{r['what']} ({r['mb']} MB)"
                                           for r in safe))
    if keep:
        text += ("; cannot: " + ", ".join(r["what"] for r in keep))
    text += f". Warn threshold {warn_percent}%."
    return text


def boot_line(store, data_dir: str, warn_percent: int = 85) -> str:
    """A box already over the threshold says so once at boot, and a restart
    does not say it again until it has been under in between."""
    m = measure(data_dir)
    state = "over" if over(m, warn_percent) else "under"
    try:
        was = store.kv_get(KV_STATE, "")
        said = store.kv_get(KV_BOOT_SAID, "")
        store.kv_set(KV_STATE, state)
    except Exception:       # noqa: BLE001
        was, said = "", ""
    if state != "over":
        return ""
    if said == str(warn_percent) and was == "over":
        return ""           # already said for this threshold, still over
    try:
        store.kv_set(KV_BOOT_SAID, str(warn_percent))
    except Exception:       # noqa: BLE001
        pass
    return line(m, warn_percent)
