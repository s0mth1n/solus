# One screen

Every row before this answers one question. This asks them all at once:

```sh
sudo solus-ctl report        # or: python -m stick --status /etc/solus/config.yaml
```

```
solus 1.0.0: something is wrong
  [BAD ] health: process is not running (data-dir lock missing); no channel can reach it: app api not listening on 8787 (ConnectionRefusedError)
  [ok  ] sandbox: shell commands are confined (/bin/bwrap)
  [ok  ] shell: runs as solus-shell
  [ok  ] update: can (d6aa553 on main, runs /usr/bin/sudo -n bash /opt/solus/deploy/install.sh --upgrade)
  [ok  ] disk: 1.9% used, 506006 MB free, data dir 1 MB (other 1 MB). Warn threshold 85%.
  [ok  ] memory: 1.2% of the 1993 MB limit (23 MB resident, limit from MemTotal) - fine.
  [ok  ] backup: newest solus-20261216-130921.db, 0.0 days old, 0.25 MB, restores cleanly (schema 3, 12 messages, 0 facts, 0 memory files); 1 kept.
  [ok  ] process: 0.06s cpu, 23.9 MB rss, 7 fds, data 1.02 MB, 506007 MB free on disk
```

Sections, in order: health (process, store, channel, providers), sandbox (is
the shell confined), shell (which identity a command runs as), update (can
this box update itself), disk, memory, backup, budget (what the process is
using). Each one is independent: a section
that cannot answer says so in its own line and does not take the others down.

Exit 0 when every section is fine, 1 when any is bad, 2 when the config will
not load. `--json` gives the same thing as data.

The lines are the ones the other rows already print, not a second set of
numbers: `health.render`, `diskguard.line`, `mempressure.line`,
`backupcheck.line`, and the process line from `budget.report`. If a number is
wrong here it is wrong there too, which is the point.

Tests: `backend/tests/test_boxreport.py` (every section answers, a broken
backup is named while the rest still answer, the header says which it is, and
the exit code follows the worst section).
