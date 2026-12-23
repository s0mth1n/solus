"""Print the last retention report. Operator-only, read-only.

The report is what the store's own retention pass wrote when it last ran
(stick/store.py, kv key "last_prune_report"): how many messages, archive
rows, seen marks, audit rows, schedule runs and session-trash rows it
removed, what it kept back and why, and the retention settings it used.

This command only reads that stored report and prints it. It runs no
retention logic of its own and writes nothing - a second implementation of
the policy is how two answers to "what did it delete" start to disagree. If
the pass has never run, it says so rather than reconstructing a report.

    python3 backend/scripts/prune_report.py            # the stored report
    python3 backend/scripts/prune_report.py --json     # the raw record
    python3 backend/scripts/prune_report.py --data DIR # a non-default box
"""
import argparse
import json
import os
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# the order the report is read in: what went, then what stayed, then the
# policy it was measured under. Unknown keys are still printed, last, so a
# field added by the store is never silently dropped by this reader.
GONE = ("messages", "archive", "seen", "audit", "schedule_runs",
        "session_trash", "orphan_pdfs", "vacuumed")
KEPT = ("kept_uncheckpointed_messages", "kept_current_fact_sources",
        "kept_recent_archive_rows")
POLICY = ("archive_retention_days", "archive_max_unprotected_rows")


def _data_dir(explicit: str = "") -> str:
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    env = os.environ.get("STICK_DATA_DIR") or os.environ.get("STICK_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(os.path.expanduser("~"), ".solus")


def stored_report(data_dir: str):
    """The last retention report, or None when the pass has never run.

    Read straight from the store's own table: opening the store through
    Store() would create the database when it is absent, and a read-only
    command must not make the file it was asked to read.
    """
    import sqlite3
    path = os.path.join(data_dir, "stick.db")
    if not os.path.exists(path):
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise SystemExit(f"could not open {path} read-only: {e}")
    try:
        try:
            row = db.execute(
                "SELECT v FROM kv WHERE k='last_prune_report'").fetchone()
        except sqlite3.Error as e:
            raise SystemExit(f"{path} has no kv table ({e}); nothing to read")
    finally:
        db.close()
    if not row or not row[0]:
        return None
    try:
        got = json.loads(row[0])
    except (TypeError, ValueError):
        return {"unreadable": str(row[0])[:400]}
    return got if isinstance(got, dict) else {"unreadable": repr(got)[:400]}


def render(rep: dict) -> str:
    if "unreadable" in rep:
        return ("The stored retention report could not be read as a record: "
                + rep["unreadable"])
    lines = ["Last retention pass, as the store recorded it:"]
    for group, title in ((GONE, "removed"), (KEPT, "kept"),
                         (POLICY, "policy")):
        for key in group:
            if key in rep:
                lines.append(f"  {title}: {key} = {rep[key]}")
    for key in sorted(set(rep) - set(GONE) - set(KEPT) - set(POLICY)):
        lines.append(f"  other: {key} = {rep[key]}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Print the last retention report the store wrote. "
                    "Reads only; runs no retention and writes nothing.")
    ap.add_argument("--data", default="",
                    help="the data folder (default: $STICK_DATA_DIR, else "
                         "~/.stick)")
    ap.add_argument("--json", action="store_true",
                    help="print the stored record itself")
    args = ap.parse_args(argv)

    data_dir = _data_dir(args.data)
    try:
        rep = stored_report(data_dir)
    except SystemExit:
        raise
    if rep is None:
        print(f"No retention report in {data_dir}: the pass has not run "
              "yet, so there is nothing to report.")
        return 1
    print(json.dumps(rep, indent=2, sort_keys=True) if args.json
          else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
