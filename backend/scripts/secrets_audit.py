#!/usr/bin/env python3
"""What is already stored: an inventory of secret-shaped text, counts only.

Read only. It opens the store, walks every text column the schema has (chat
history, the FTS shadow tables, facts, kv, whatever a migration added) and
prints how many matches of each kind sit in each table and column. It never
prints, returns or logs a match, and it changes nothing.

    python3 scripts/secrets_audit.py --db /path/to/stick.db
    python3 scripts/secrets_audit.py --db ... --json

Exit 0 = clean, 1 = findings. The purge, when it is wanted, is a separate
decision: stick/audit.py's secret_audit(scrub=True) rewrites in place and
keeps the row.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from stick import audit                      # noqa: E402
from stick.store import Store                # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="secrets_audit.py")
    ap.add_argument("--db", required=True, help="path to stick.db")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not os.path.exists(a.db):
        print(f"no store at {a.db}")
        return 2
    store = Store(os.path.dirname(os.path.abspath(a.db)) or ".")
    inv = audit.secret_inventory(store)
    if a.json:
        print(json.dumps(inv, indent=1, sort_keys=True))
    else:
        print(f"scanned {inv['rows_scanned']} rows over "
              f"{inv['columns_scanned']} text columns")
        if inv["clean"]:
            print("clean: nothing stored looks like a secret")
        else:
            print(f"{inv['total']} matches by kind: "
                  + ", ".join(f"{k}={v}" for k, v in
                              sorted(inv["by_kind"].items())))
            for place, kinds in sorted(inv["places"].items()):
                print(f"  {place}: " + ", ".join(
                    f"{k}={v}" for k, v in sorted(kinds.items())))
    return 0 if inv["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
