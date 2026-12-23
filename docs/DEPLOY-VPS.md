# Deploy on a headless Linux VPS (Nano: 1 CPU / 512 MB)

Solus is one process: Telegram long polling in, free model providers out.
No app, no phone, no inbound port. This doc prepares a host and installs,
upgrades, rolls back or removes it. Nothing here signs up for or hosts
anything.

## 1. The one command

```sh
sudo SOLUS_GIT_TOKEN=<pat> SOLUS_TG_TOKEN=<bot token> SOLUS_TG_USER_ID=<your id> \
  bash deploy/install.sh
```

Run it from a checkout of this repo (`git clone` it anywhere first, for
example `/root/solus`). `SOLUS_GIT_TOKEN` is the classic PAT with `repo`; it
is used only for the clone and is never written into the tree or passed in
argv.

Optional: `SOLUS_BRANCH` (default: the branch the script runs from),
`OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, `NVIDIA_API_KEY_2`, `GROQ_API_KEY`,
`ZAI_API_KEY`. Preview without changing anything: `SOLUS_DRY_RUN=1`.

What it does, printing a step line for each:

1. host packages (`python3`, `python3-venv`, `pip`, `git`, `bubblewrap`,
   `ca-certificates`, `ffmpeg`)
2. a 1 GB swapfile if the box has under 1.5 GB of RAM and no swap
   (`fallocate` + `mkswap` + `swapon`, and the fstab line, because on 512 MB
   a pip install or a memory spike otherwise takes the agent down with it)
3. the `solus` system user (nologin, home `/var/lib/solus`)
4. the code in `/opt/solus`
5. the venv and `backend/requirements.txt`
6. `/etc/solus/config.yaml` (0640, group `solus`) and the data dirs
   (`/var/lib/solus` 0750)
7. `/etc/solus/solus.env` (0600, owner `solus`) with the keys from the
   environment
8. the logrotate rule `/etc/logrotate.d/solus`
9. the unit `/etc/systemd/system/solus.service`, `enable` + `restart`, then
   the preflight (`--check`) and the health check

Paths are fixed, and `deploy/solus.service` assumes them:

| what | where |
| --- | --- |
| code + venv | `/opt/solus` |
| config + keys | `/etc/solus/config.yaml`, `/etc/solus/solus.env` |
| data (memory, db, backups) | `/var/lib/solus/data` |
| unit | `/etc/systemd/system/solus.service` |
| operator command | `/usr/local/bin/solus-ctl` |
| logs | the journal, `/var/log/journal` |
| log rotation | `/etc/logrotate.d/solus` |

The installer writes the config for a VPS: `telegram.enabled: true`, your
numeric Telegram id in `allowed_users` (several, comma-separated, if you have
more than one account), `paths.data` under `/var/lib/solus`, `app_api` off
unless you have a phone app pointed at the box, `limits.workers` by host size
(2 on a Nano; in-process workers, the providers do the heavy lifting), and
`deployment: "the owner's VPS (systemd)"`. Edit `/etc/solus/config.yaml` afterwards for anything else.

`bubblewrap` gives each shell command a read-only host and no network. If it
is missing, Solus runs the shell with plain limits and says so in `doctor`.

No browser on the Nano: an idle headless Chromium alone measures ~230 MB
(plus ~180 MB per isolated context, 12-09 PSS bench), which leaves no safe
room beside the agent. `browser_contexts_max` derives 0 from the RAM and
browser tools decline cleanly; jobs that need page interaction report blocked
naming the missing browser. Do not install Chromium here.

## 2. The unit

`User=solus`, `Restart=always`, `RestartSec=5`, `WantedBy=multi-user.target`:
it comes back after a reboot (enable), after a crash and after a `kill`
(restart), and it never runs as root. `ExecStartPre` runs `--check`, so a
config that does not load fails the start instead of half-starting.
`MemoryMax=350M` plus the 1 GB swap keeps a 512 MB host responsive; the agent
idles around 150-250 MB.

```sh
systemctl status solus
journalctl -u solus -f          # logs; "solus up" means polling started
sudo solus-ctl restart          # also: start, stop, status
sudo solus-ctl logs             # journalctl follow
```

Logs go to the journal, which rotates itself. `logrotate` also covers
`/var/lib/solus/log.jsonl` and `/var/lib/solus/data/log.jsonl`: weekly, four
kept, compressed, `copytruncate` so the running process keeps its handle.
Nothing grows without bound.

## The operator command

Before deploying, rehearse it: `cd backend && python3 -m stick --rehearse`
runs this same installer into an empty root with no root or systemd needed, then
proves the preflight, the start, a first answer and a restart
(docs/REHEARSAL.md). It rehearses the committed tree, so commit first.

`solus-ctl` is written by the installer and works from anywhere on the box.
Every mode it has:

| mode | what it does |
| --- | --- |
| `health` | is it up, can the store open, is a channel reachable, which providers have keys |
| `check` | the preflight systemd runs before every start: does the config load |
| `report` | the whole box on one screen: health, disk, memory, backup, budget |
| `budget` | what the stores hold against their bounds, and what the process is using |
| `version` | the release number and the build hash |
| `whats-new` | what changed since he last asked |
| `backups` | does the newest backup actually restore, and what is in it |
| `smoke` | the deploy path end to end with a fake token and a mocked model |
| `update` | whether this box can update itself, and `update now` to run the same upgrade `/update` runs, behind the same approval in chat |
| `logs` | follow the journal |
| `doctor` | the self-check, and with `--fix` the repairs that cannot lose data: a missing data folder, wrong modes, a stale lock, a schema version behind this build. `--dry-run` lists what it would change and changes nothing; `--json` for a machine |
| `restart`, `start`, `stop`, `status` | the systemd unit |

A mode the installer does not write is a bug in this table, and a mode this
table does not list is a bug in the doc: `tests/test_ctl_modes.py` reads both
and fails if they disagree.

## 3. Health

```sh
sudo solus-ctl health
sudo -u solus /opt/solus/venv/bin/python -m stick --health /etc/solus/config.yaml --json
```

It answers four things and exits non-zero if any is wrong:

```
process:   up
store:     opens
channel:   reachable (app api listening on 8787)
providers: 1/7 with a key (openrouter-free)
telegram:  off
status:    ok
```

- **process**: the data-dir lock is held by a live process, with its pid
- **store**: `solus.db` opens read-only and `kv` reads. A database that exists
  but will not open is the failure a running process hides until it restarts,
  so it is checked rather than assumed
- **channel**: Telegram `getMe` answered, or the app API is listening on its
  loopback port. One is enough; neither is a failure
- **providers**: how many configured providers have their key in the
  environment. It prints `set`/`missing`, never a key

After a restart the same command should show `process: up` with a new pid and
`status: ok`.

## 4. Upgrade

Run the same command again. The code in `/opt/solus` is refreshed to
`origin/<branch>`, the venv is topped up, `config.yaml` and `solus.env` are
left alone (a missing key is appended, an existing one is never rewritten),
the unit is reinstalled, and the service is restarted only if the preflight
passes. The data directory is not touched. Before the code is replaced, the
revision being replaced is written to `/opt/solus/.previous-revision`.

If the new code fails its preflight the service is not restarted, so the old
process keeps running on the old code, and `--rollback` puts the files back to
match it.

The same upgrade can be run from chat: `/update` says what is installed and
what it would run, `/update now` puts that command behind an approval card.
It needs the token the installer keeps in `/etc/solus/git-token`
(docs/UPDATE.md).

## 5. Rollback

```sh
sudo bash deploy/install.sh --rollback
```

Checks out the revision in `.previous-revision`, reinstalls the requirements
and restarts. Data and config are untouched. With nothing recorded it says so
and exits non-zero rather than guessing.

## 6. Uninstall

```sh
sudo bash deploy/install.sh --uninstall           # keeps his data
sudo bash deploy/install.sh --uninstall --purge   # removes it too
```

Without `--purge`: stops and disables the service, removes the unit,
`solus-ctl` and `/opt/solus`. `/var/lib/solus` and `/etc/solus` stay, and the
script prints that they are untouched. Reinstalling later finds the same
memory, database and config.

With `--purge`: removes those two directories as well. That is the only path
that deletes the agent's memory, and it has to be asked for by name.

Both forms remove exactly what the install recorded making, from
`/etc/solus/install-manifest.txt` (the code, the unit, `solus-ctl`, the
rotation rule, the shell user and its folder, the swapfile line), print each
one as it goes, and say what they kept. Anything that is not in the manifest is
not touched. docs/UNINSTALL.md has the detail.

## 7. If something goes wrong

```sh
journalctl -u solus -n 100 --no-pager
sudo solus-ctl check
sudo solus-ctl health
```

`--check` says what in the config does not load (exits 0 and prints "ok" when
config parses, the token and at least one provider key are set, the data dir
is writable, and bubblewrap state is known); `--health` says which of the four
things is wrong. The installer is idempotent: fix the input and run it again.

Backups: data/backups (weekly, also sent to you in Telegram). Restore steps
are in HOSTING.md.

## Sandbox is required in production

Run the cloud profile with `SOLUS_REQUIRE_SANDBOX=1`. The path guardrail in
`stick/shellrun.py` (confine / confine_cmd) is a guardrail, not the boundary:
it refuses traversals, symlinks out of his folder, variable-built paths, writes
to system roots and the bare root, and it cannot confine an arbitrary
interpreter (`python3 -c "open(chr(47)+chr(101)).read()"` passes it). The
boundary is bwrap. An instance without bwrap is a development instance, and the
app refuses to start unsandboxed when this is set.

Secrets at rest: data/secrets.json is encrypted with data/secrets.key
(0600). Back the key up with the data dir or the stored secrets are
unreadable after a restore; never copy the key into the repo, a chat or a
snapshot you share. `solus doctor` flags either file if its mode loosens; `python -m stick doctor /etc/solus/config.yaml --fix` puts the mode back (0600) along with the data folder's (0700), and clears a stale `solus.pid` left by a killed process.

## Recompute after the merge, never before

A branch can be green on its own tree and wrong on the tree it produces: its
sentences agree with its own table, the merge brings in a cell from elsewhere,
and the headline then describes a table nobody will ever see. Twice on 12-17 a
figure was quoted from a branch's own arithmetic and did not survive the merge.
So the rule is one line: after any merge that touches a document carrying
numbers, recompute the numbers from the merged tree before the push - not from
the branch, and not from the base. The guards parse the sentences and recompute
from the rows, so they catch a headline that describes a table nobody would see;
what they cannot catch is a branch whose own arithmetic is self-consistent and
whose merge is not. That gap is closed by running them on the merge commit.

The same rule, in a prompt budget (12-17). Two lanes each measured the front
prompt at 17775 - one on a tree without rule 14, the other on a tree without
the untrusted-block sentence - and each was right about the tree it held. The
merge stacked them: 17775, then 17995, then 18121, then 18127 against a 17850
ceiling, and the budget test went red on main with nobody's branch at fault. A
number measured on a branch is a claim about a tree nobody ships, so a budget
is only true of the merge commit and has to be re-measured there. The rule for
the next lane: measure the merge, and say which commit you measured.

**And a test that builds a string the product does not send is measuring a
product that does not exist.** `tests/test_prompt_registry.py` bounded
`prompts.front_system`, which is the typed prompt only; a turn also sends the
weekdays ahead, the phone line, the ruled-out list, today's notes, the owner
profile, kept facts, running tasks and the summary block, which measured 1558
characters more. So the prompt could rot in the part no test built: it did, and
for as long as it took someone to build the real message, the prompt told the
model to call `history_detail`, a tool a later change had renamed. Every tool
test passed, because the tool was fine and the sentence pointing at it was not.
Three bounds now, all built from `agent._front_messages`, the call the turn
makes: the typed prompt at 17850, the assembled message with an empty store at
19483, and the assembled message with his profile and the summary at their caps
at 24293. The last is the one that matters most: it is the only part of the
prompt that grows with him rather than with code someone wrote, and a prompt
that quietly doubles over a year is not noticed until the model gets worse.
