"""The branch nobody exercises until the night it matters.

main 12-17: install.sh --rollback asks upgrade.rollback_plan what to do with
the data before it moves the code, and refuses when the store is newer than the
revision being restored and no pre-migration backup was recorded:

    install.sh:486-487
    [ -n "$backup" ] && [ -f "$backup" ] || die "the data is newer than $was
    and no pre-migration backup was recorded; restore one by hand before
    rolling back"

That line is the one that stops old code landing on new data, and it is only
reached when a rollback is attempted across a schema change with a missing
backup - which is exactly the night it matters. So the plan it reads is pinned
here, three ways: the refusal, the restore when a backup exists, and the plain
code-only rollback when the schema did not move.
"""
import json
import os

import pytest

from solus import migrations, upgrade
from solus.store import Store


def _dir_with_store(tmp_path):
    """A data dir whose store is at the schema this code writes."""
    d = tmp_path / "data"
    s = Store(str(d))
    s.kv_set("k", "v")
    s.close()
    return str(d)


def _record(data_dir, schema, backup=""):
    with open(os.path.join(data_dir, ".previous-version"), "w") as f:
        json.dump({"revision": "64f80c7", "version": "1.0.0",
                   "schema": schema, "backup": backup}, f)


def test_a_newer_store_with_no_backup_is_the_refusal(tmp_path):
    d = _dir_with_store(tmp_path)
    _record(d, schema=3)                 # the revision being restored
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "restore", plan
    assert plan["backup"] == "", plan    # nothing to restore: install.sh dies
    assert "no pre-migration backup was recorded" in plan["reason"], plan
    assert "restore one by hand" in plan["reason"], plan


def test_a_newer_store_with_a_backup_restores_it_with_the_code(tmp_path):
    d = _dir_with_store(tmp_path)
    _record(d, schema=3, backup="/var/lib/solus/backups/pre-migration-x.db")
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "restore", plan
    assert plan["backup"].endswith("pre-migration-x.db"), plan
    assert "the pre-migration backup goes back with the code" in plan["reason"]


def test_a_store_at_the_same_schema_rolls_back_the_code_only(tmp_path):
    d = _dir_with_store(tmp_path)
    _record(d, schema=migrations.CURRENT)
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "code", plan
    assert plan["backup"] == "", plan
    assert plan["reason"] == ("the schema did not move forward, so only the "
                              "code goes back"), plan


def test_a_store_at_the_targets_schema_rolls_back_the_code_only(tmp_path):
    """The state his data is in after a rollback has actually landed.

    The other same-schema case builds the store at this code's schema, which
    pins "equal to what this code writes" and not "equal to what the record
    says". Here the store is at 3 and the record says 3: nothing to restore,
    the code goes back alone. It is the only case that tells the two readings
    of the same-schema arm apart (gate 7, 12-17).
    """
    import sqlite3
    d = _dir_with_store(tmp_path)
    con = sqlite3.connect(os.path.join(d, "solus.db"))
    con.execute("PRAGMA user_version=3")
    con.commit()
    con.close()
    _record(d, schema=3)
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "code", plan
    assert plan["backup"] == "", plan
    assert plan["from"]["schema"] == 3, plan
    assert plan["reason"] == ("the schema did not move forward, so only the "
                              "code goes back"), plan
