# Releases

What he is running is a release number with the build hash beside it, and what
changed is a changelog entry written for him. Neither answer comes from git.

```sh
python -m solus --version      # solus 1.0.0 (build d6aa553), released 2026-12-16
python -m solus --whats-new    # the entries since he last asked
python -m solus --migrations   # the schema versions, with what each does
```

## The two records

- `VERSION` at the repo root: the release number, and the only thing a
  release bumps.
- `CHANGELOG.md` at the repo root: one entry per release, newest first, in
  three sections: **what changed**, **what it means for him**, **what he has
  to do**.

The build hash is never stored in either: `buildinfo.sha()` reads it at run
time (a `BUILD` file on a host with no `.git`, the environment, or git).

"Since he last looked" is the last release this box answered for, kept in kv
(`release_last_seen`). `--whats-new` prints the entries newer than that and
moves the mark, so asking once is looking. The first time, everything newer
than the release the data dir was created at is shown.

## Cutting a release

```sh
python3 scripts/release.py --new        # the next number
python3 scripts/release.py 1.0.1        # release it
python3 scripts/release.py --check      # is the current one releasable?
```

`release.py 1.0.1` refuses to write `VERSION` unless `CHANGELOG.md` already
has an entry for `1.0.1` with all three sections and at least one bullet:

```
refused: CHANGELOG.md has no entry for 1.0.1. Write the entry first: what
changed, what it means for him, what he has to do.
```

That is the whole point of the command: a version cannot be cut without a
changelog entry, so the number and the story of it cannot drift apart.

## Where the version shows up

- `python -m solus --version`, and `--health` / `solus-ctl health`, which
  prints `version:   1.0.0 (build d6aa553)` as its first line
- `doctor status` (the app's Status screen): the version, the build, and the
  newest changelog entry
- the header of every one-time web page the box serves
- `/v1/version`, which used to answer a hardcoded `"1"`

## Upgrades that need a migration

When a store needs migrations, the store writes one line to `log.jsonl`
before it runs them, naming what will happen to his data:

```
upgrade: the store needs schema migration 2, 3; it changes data (mark tasks
already done as delivered, so the outbox does not re-send them; mark
pre-upgrade tasks as acked, so a boot is not a burst of announcements) and a
verified backup is taken first.
```

`store.upgrade_notice` carries the same line for the app to show. A
brand-new store gets no notice: there is nothing of his in it. The changelog
entry for a release says what the migration will do in his words, in **what
he has to do**.

## Tests

`backend/tests/test_releases.py`: the version is a number with a build beside
it, the current version has a complete changelog entry written in sentences,
`--whats-new` shows everything once and nothing the second time, version
order is numeric, the upgrade notice names what will happen to his data, the
release command refuses a version with no entry (and an entry missing a
section), and the version reaches health and the web page header.
