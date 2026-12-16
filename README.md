# solus

<<<<<<< HEAD
A personal agent that lives on a small VPS and talks to you on Telegram. It
remembers you across sessions, runs work in the background and reports back,
and reaches your mail, calendar, drive, documents and a real browser when a
task needs them. One process, one owner, no inbound port, and the free model
tiers first so it costs nothing to run.
=======
Solus: a personal agent. Pure chat: Telegram is the only interface. <!--claim: telegram_only | code=solus/messaging.py::telegram -->
Runs always-on on a headless Linux VPS (1 core / 2 GB design envelope).
Deploy is one command: `deploy/install.sh`, documented in **DEPLOY.md**. <!--claim: one_command_deploy | file=deploy/install.sh | file=DEPLOY.md -->
Free model providers only (NVIDIA NIM, OpenRouter free tiers), zero cost,
everything configurable in config.yaml.
>>>>>>> solus/docs-gate

## What it costs

<<<<<<< HEAD
- **The model calls: nothing by default.** The provider chain starts with the
  free tiers (OpenRouter free, NVIDIA NIM, Groq) and fails over between them.
  A paid key works if you add one, and it is your choice.
- **The box: a 1 core / 2 GB VPS is the design envelope**, and 1 GB of RAM is
  enough with the swapfile the installer makes. Idle, the process sits at
  about 100 MB resident and 0.03 s of CPU per 45 s (measured, see
  [docs/BUDGET.md](docs/BUDGET.md)).
- **Disk: it stays bounded.** Every store that grows has a rule and a
  rollup, so a year of use does not fill a 20 GB disk
  ([docs/BUDGET.md](docs/BUDGET.md)).
- Nothing here signs up for, hosts or bills for anything.

## What you need before you start

- A Linux VPS you can `sudo` on (Debian or Ubuntu; anything with
  `apt-get`, `dnf` or `apk`).
- A Telegram bot token from BotFather, and your numeric Telegram user id.
- A classic GitHub PAT with `repo`, because the repository is private.
- Optional: a model provider key, if you want a paid one in the chain.

## Install

```sh
sudo SOLUS_GIT_TOKEN=<pat> SOLUS_TG_TOKEN=<bot token> SOLUS_TG_USER_ID=<your id> bash deploy/install.sh
```

Run it from a checkout of this repo. That one command installs the host
packages, makes the `solus` system user, puts the code in `/opt/solus`,
builds the venv, writes `/etc/solus/config.yaml` and `/etc/solus/solus.env`
with the right modes, installs the systemd unit and the log rotation rule,
enables it, starts it, and then runs the preflight and the health check.
Re-running it is the upgrade; `--rollback` and `--uninstall` are the other
two modes. Full detail, including what a rollback does and what uninstall
keeps: [docs/DEPLOY-VPS.md](docs/DEPLOY-VPS.md).

Prove the whole path in about ten seconds, including the failures a fresh
box hits and what each one prints:

```sh
python3 scripts/quickstart.py
```

Check it came up:

```sh
sudo solus-ctl health
```

```text
version:   1.0.0 (build d6aa553)
process:   up
store:     opens
channel:   reachable (app api listening on 8787)
providers: 1/7 with a key (openrouter-free)
telegram:  off
status:    ok
```

## Talk to it

Message the bot on Telegram from the account you put on the allowlist. That
is the whole interface: chat, tasks, reminders and reports all happen in that
thread. Ask it anything you would ask a person with a shell and your
accounts, or tell it to do something and it will report back when it is done.

Commands, if you would rather ask the box than the bot:

```sh
sudo solus-ctl version          # what this build is
sudo solus-ctl whats-new        # what changed since you last asked
sudo solus-ctl budget           # rows, disk, memory, CPU against their bounds
sudo solus-ctl logs             # follow the log
```

From a checkout instead, `cd backend` first and use `python -m solus
--version` or `--whats-new`: the package is imported from the working
directory, so it has to be the one that holds `solus/`. On a box the
`solus-ctl` forms above work from anywhere.

Useful things to say:

- "what version are you" and "what changed since I last looked" (it answers
  from `VERSION` and the changelog, not from git)
- "how is the box doing" (the health line, in chat)
- "what are you using" (rows, disk, memory, CPU against their bounds)

## What it can do

Each line is backed by code, and the marker links to it; the list with the
markers is [docs/CAPABILITIES.md](docs/CAPABILITIES.md).

- **Chat and memory.** One thread, remembered across sessions, with a
  searchable store behind it. <!-- cap: chat --> <!-- cap: memory -->
- **Background work.** Long jobs run in a worker and report back with what
  they found. <!-- cap: workers -->
- **Tools.** Shell, files, web reads, documents, images, voice, and a
  sandboxed shell that cannot see the rest of the host. <!-- cap: tools -->
- **Reminders and schedules.** Cron-shaped, delivered where you are.
  <!-- cap: reminders -->
- **Your accounts.** Google Calendar, Gmail and Drive, when you connect them.
  <!-- cap: calendar --> <!-- cap: mail --> <!-- cap: drive -->
- **Documents.** Built and edited from what you ask for, not from a template
  you have to fill in. <!-- cap: docs -->
- **Voice.** It speaks, and it transcribes voice notes you send it.
  <!-- cap: voice -->
- **A real browser** for the sites that have no API. <!-- cap: browser -->
- **Research.** Multi-step, with the sources it used. <!-- cap: research -->
- **A phone app** over a local API, on the same process. <!-- cap: app -->
- **Providers.** Free tiers first, failover and cooldowns when one is out.
  <!-- cap: providers -->
- **MCP servers** as extra tools. <!-- cap: mcp -->
- **It watches itself.** Health, a self-monitor that tells you when something
  changes, a resource budget, schema migrations and a changelog.
  <!-- cap: health --> <!-- cap: budget --> <!-- cap: migrations -->
  <!-- cap: releases --> <!-- cap: heartbeat --> <!-- cap: doctor -->
- **One-command install** with upgrade, rollback and uninstall.
  <!-- cap: install -->

## Honest limits

- **Not multi-tenant.** One agent, one owner, one data directory. There is no
  account model, no per-user isolation, and the local app API trusts whoever
  can reach its loopback port. Do not put this in front of other people.
- **It needs a key or a token to be useful.** No bot token, no conversation.
  No provider key, no model: the free tiers need an account each.
- **Not hardened for hostile input.** The shell runs under `bubblewrap` when
  it is installed, and the instance refuses to start unsandboxed when
  `SOLUS_REQUIRE_SANDBOX=1`; without it, the shell is limited by a guardrail
  rather than a boundary. See the sandbox section of
  [docs/DEPLOY-VPS.md](docs/DEPLOY-VPS.md).
- **No browser on a 512 MB box.** An idle headless Chromium does not fit
  beside the agent, so browser jobs decline cleanly there.
- **The free tiers have limits.** Per-account ceilings, cooldowns and busy
  hours are real; the chain fails over and the agent says when it cannot
  reach a model rather than pretending.
- **This is not a hosted product.** Nothing here signs up, hosts or bills for
  anything.

## The rest of the docs

Start with these; each one owns its subject and the README does not repeat
them.

| file | what it covers |
| --- | --- |
| [docs/DEPLOY-VPS.md](docs/DEPLOY-VPS.md) | the install command, paths, upgrade, rollback, uninstall, health |
| [docs/SELF-MONITOR.md](docs/SELF-MONITOR.md) | what it watches, the thresholds, when it speaks |
| [docs/BUDGET.md](docs/BUDGET.md) | every store's bound, the rollups, the measured idle cost |
| [docs/MIGRATIONS.md](docs/MIGRATIONS.md) | the schema versions, the backup, the one way back |
| [docs/RELEASES.md](docs/RELEASES.md) | the version, the changelog, the release command |
| [docs/QUICKSTART.md](docs/QUICKSTART.md) | the timed end-to-end run, and the failures a fresh box hits |
| [docs/UPGRADE.md](docs/UPGRADE.md) | upgrading a running box, and rolling back |
| [docs/DISK.md](docs/DISK.md) | the disk guard: what is growing, what can be reclaimed |
| [docs/KEY-POOL.md](docs/KEY-POOL.md) | several keys per provider, rotation on a 429, the exhaustion line |
| [docs/MEMORY.md](docs/MEMORY.md) | the memory guard: the box's own limit, pause and resume |
| [docs/BACKUP.md](docs/BACKUP.md) | whether the newest backup actually restores |
| [docs/STATUS.md](docs/STATUS.md) | the whole box on one screen |
| [docs/DISK-FULL.md](docs/DISK-FULL.md) | what happens when a write cannot complete |
| [docs/CLOCK.md](docs/CLOCK.md) | a wrong clock holds the schedules instead of misfiring them |
| [docs/REHEARSAL.md](docs/REHEARSAL.md) | the whole deploy, and an upgrade, rehearsed on a box that has never had it |
| [docs/SHELL-IDENTITY.md](docs/SHELL-IDENTITY.md) | which user a shell command runs as, and what it cannot read |
| [docs/UNINSTALL.md](docs/UNINSTALL.md) | what an uninstall removes, and what it keeps |
| [docs/UPDATE.md](docs/UPDATE.md) | updating a box from chat, behind an approval card |
| [docs/CAPABILITIES.md](docs/CAPABILITIES.md) | every capability with the code that backs it |
| [docs/DESIGN.md](docs/DESIGN.md) | the design, behaviour and parity notes |
| [docs/HOSTING.md](docs/HOSTING.md) | hosting, backups and restore |
| [CHANGELOG.md](CHANGELOG.md) | what changed in each release, written for you |
| [PROVENANCE.md](PROVENANCE.md) | where the code came from, license and attribution |

## Layout

- `backend/` the agent: chat, memory, workers, tools, the app API. Tests in
  `backend/tests/`.
- `deploy/` the install script, the systemd unit, the logrotate rule.
- `docs/` the documents above.
- `android/` the old app tree, kept for reference and not part of this
  product.
=======
    solus-ctl health    # up? which providers have keys? is Telegram live? <!--claim: health_command | code=solus/__main__.py::health -->
    solus-ctl check     # the preflight systemd runs before every start
    solus-ctl smoke     # fake token, mocked model: message in, reply out <!--claim: smoke_command | code=solus/__main__.py::smoke -->

## Layout

- backend/   the agent (Python): chat, layered memory, workers, tools,
  the app API, WhatsApp history import. Tests in backend/tests/. <!--claim: tests_in_backend | file=backend/tests/test_core.py -->
- android/   the old app tree (Kotlin). NOT part of this product; kept
  for reference.
- docs/      DESIGN.md (capability/behavior parity, import, hosted
  deployment, execution sandbox, environment parity), the owner's
  directives note, and the rest. APP_INTERFACE.md and legacy/ are the old
  app contract and on-device docs, kept for reference only.

## Where it came from

The backend was built in s0mth1n/solus-agent (branch integration/review)
and imported here on 2026-12-08 as a clean tree; history stays there.
Attribution and license notes: PROVENANCE.md and NOTICE.
>>>>>>> solus/docs-gate
