# What changed

One entry per release, newest first. Written for him: what changed, what it
means for him, and anything he has to do. The version in each heading is the
one in `VERSION`; a release cannot be cut without an entry here.

## 1.0.0 - 2026-12-16

The first release that is meant to be installed on a box rather than run out
of a checkout.

**What changed**

- Installing on a VPS is one command. It sets up the host packages, a system
  user, the data directory with the right modes, the config and key files, a
  systemd unit that restarts on failure and starts on boot, log rotation, and
  then runs the preflight and the health check.
- Upgrading is the same command again, and it keeps the data directory and
  the config. It records the revision it replaced, so `--rollback` can go
  back one step. Uninstalling keeps the data unless `--purge` is asked for.
- The box watches its own health and tells him when something changes:
  the store will not open, the channel is unreachable, disk is nearly full,
  every provider has been down for half an hour, the audit chain breaks. One
  line, with the one thing to do, and one line when it comes back.
- Every store that grows has a bound and a rule: messages, audit, usage,
  scheduled runs, deliveries, memory, job output, logs. What a rule takes out
  is counted first, so the number survives the rows.
- The store has a schema version and numbered migrations. A store from an
  older build upgrades itself on open, with its rows intact. A store from a
  newer build refuses to open and says so rather than being half-read.
- The box reports what it is: a version number, the build hash, and what
  changed since he last asked.

**What it means for him**

- A fresh box is a working agent in one command, and a reboot is not
  something he has to think about.
- When something goes wrong at 3am, he hears about it once instead of
  finding out by asking. When it comes back, he hears that once too.
- The box does not slowly eat the disk. The numbers are one command away.
- An upgrade is safe to run: the data is kept, a backup is taken before a
  migration that touches it, and there is a way back one step.

**What he has to do**

- Nothing, on a fresh install.
- On an existing box: run the install command once. The first start after
  that runs three schema migrations (adds the newer columns, marks already
  done tasks as delivered so they are not re-sent, marks old tasks as acked
  so a boot is not a burst of announcements). It takes a verified backup into
  `data/backups/pre-migration-v3-*.db` first and logs where it is.
