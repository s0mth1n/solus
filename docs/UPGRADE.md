# Upgrading a running install, and going back

An upgrade is the same command as the install:

```sh
sudo SOLUS_GIT_TOKEN=<pat> bash deploy/install.sh
```

It keeps the data directory, the config and the keys, brings the schema
forward, and puts the instance back up on the new version. `--rollback` puts
the previous version back, with the data it had.

## What an upgrade does, in order

1. **Fetch, then compare.** If the running revision is already
   `origin/<branch>`, it says `already current: 1.0.1 (2b8039a), nothing to
   do` and stops. No restart for a no-op.
2. **Preflight the migrations on a copy.** The new revision is staged in a
   temporary git worktree, and `python -m stick --upgrade-check` runs its
   migrations against a *copy* of the live database. Nothing in the data
   directory is touched by this step. If a migration cannot run, the install
   stops here, still on the old version and still running:
   `upgrade: migration 5 (v5) cannot run: RuntimeError: ... The install stays
   on the version it is running and nothing was changed.`
3. **Record where it came from** in `<data dir>/.previous-version`: the
   release number, the build, the revision, the schema version, and later the
   pre-migration backup. A rollback needs all five to be honest.
4. **Check out the new revision, then migrate his data** with
   `python -m stick --migrate <config>`. The data migration takes a verified
   backup first (`data/backups/pre-migration-v<N>-<stamp>.db`), and its path
   goes into the record. An upgrade either finishes migrated or says why not.
5. **The rest of the install**: venv topped up, config and keys left alone,
   unit reinstalled, restart, health.

## What a rollback does

```sh
sudo SOLUS_GIT_TOKEN=<pat> bash deploy/install.sh --rollback
```

It reads `.previous-version` and decides between two real cases, saying which
before it acts:

- **the schema did not move**: only the code goes back
  (`data: the schema did not move, so only the code goes back`).
- **the schema moved forward**: the old build cannot read the newer schema
  (it would refuse to open it), so the pre-migration backup goes back with
  the code:
  `data: the data is at schema 4 and 1.0.0 reads 3, so the pre-migration
  backup goes back with the code`.

If the schema moved and no backup was recorded, it refuses and says to
restore one by hand. The replaced database file is kept aside as
`solus.db.replaced-<stamp>`, never deleted: an upgrade that went wrong is
evidence.

Config and keys are never touched by either direction.

## A real upgrade, then a real rollback

From `scripts/`-level tooling on this box, with the origin built from the
working tree and a second release commit on top:

```
== before the upgrade
   version: 1.0.0 | schema: 3 | data: {'his_memory': 'he likes tea'}

== upgrade to 1.0.1
    updating the existing checkout to origin/main
    [4b/9] upgrade preflight
    recorded the version being replaced: 1.0.0 (c8987a0)
    migrate: schema 3 -> 4 (1 migration(s))
    migrate: backup before the change: .../data/backups/pre-migration-v4-20261216-122442.db
    pre-migration backup recorded for a rollback: .../pre-migration-v4-20261216-122442.db
   version: 1.0.1 | schema: 4 | data: {'his_memory': 'he likes tea', 'upgraded_to': '1.0.1'}
   config unchanged: True | keys unchanged: True
   recorded: 1.0.0 c8987a0 schema 3 backup pre-migration-v4-20261216-122442.db

== a second upgrade
    already current: 1.0.1 (2b8039a), nothing to do
    install: already current, nothing changed

== rollback
    now 1.0.1 (2b8039a), going back to 1.0.0 (c8987a0)
    data: the data is at schema 4 and 1.0.0 reads 3, so the pre-migration backup goes back with the code
    restored .../pre-migration-v4-20261216-122442.db
    rolled back to 1.0.0 (c8987a0); config and keys were not touched
   version: 1.0.0 | schema: 3 | data: {'his_memory': 'he likes tea'}
   config unchanged: True | keys unchanged: True

== upgrade with a migration that cannot run
    upgrade: migration 5 (v5) cannot run: RuntimeError: this migration cannot run. The install stays on the version it is running and nothing was changed.
    install: the upgrade cannot run: a migration failed above. Nothing was changed; still running 1.0.0 (c8987a0)
   version: 1.0.0 | schema: 3 | data: {'his_memory': 'he likes tea'}
```

## The commands this relies on

```sh
python -m stick --upgrade-check /etc/solus/config.yaml   # would the migrations run?
python -m stick --migrate /etc/solus/config.yaml         # bring the data up now
```

`--upgrade-check` runs the migrations on a copy and touches nothing.
`--migrate` is what the install runs after the code changes, and what a
person can run by hand.

## Tests

`backend/tests/test_upgrade.py` builds a repository from the working tree,
installs it into a temp root, writes his data, then makes a real release
commit (VERSION bumped and one more migration) and runs the real install
script:

- the upgrade keeps his data, config and keys, and the migration really ran
  on the live database
- the version it came from is recorded, with the backup
- a rollback puts the previous version back, restores the data with it, and
  consumes the record
- a migration that cannot run leaves the install on the old version, his data
  byte-for-byte as it was, and says so
- a second upgrade is a no-op that does not restart anything
