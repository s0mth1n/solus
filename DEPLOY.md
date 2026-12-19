# Deploy Solus on a VPS

One process, one chat, Telegram in and out. No app, no phone, no inbound
port. A fresh 1 GB VPS goes from nothing to a running agent with one command,
and the only thing that command needs from you is two values.

## The one command

On the VPS, as root (replace the three `<...>` values):

    sudo SOLUS_GIT_TOKEN=<your GitHub PAT> \
         SOLUS_TG_TOKEN=<the BotFather token> \
         SOLUS_TG_USER_ID=<your numeric Telegram id> \
         bash deploy/install.sh

Run it from a checkout of this repo on the box. If the repo is not there yet,
clone it once (the repo is private, so the clone needs the same PAT), then run
the command above from inside it:

    sudo git clone --branch solus/deploy-ready \
      https://github.com/s0mth1n/solus.git /opt/solus-src
    cd /opt/solus-src && sudo SOLUS_GIT_TOKEN=<pat> SOLUS_TG_TOKEN=<token> \
      SOLUS_TG_USER_ID=<id> bash deploy/install.sh

The install command is idempotent: the same command is the update path. It
refreshes the code, tops up the venv, leaves `config.yaml` and `solus.env`
alone, and restarts the service only if the preflight passes.

What it does, in order: host packages (python3, venv, git, bubblewrap), a 1 GB
swapfile on a small box, the `solus` system user, the code in `/opt/solus`, the
venv, `/etc/solus/config.yaml` (from `backend/config.example.yaml`, with the
deploy overrides applied), `/etc/solus/solus.env` (0600, the keys), the systemd
unit, `solus-ctl`, then preflight, start, and a health check.

## What you have to do

1. **BotFather token.** Message @BotFather on Telegram, `/newbot`, pick a name,
   and it gives you a token like `123456789:AA...`. That is `SOLUS_TG_TOKEN`.
2. **Your numeric Telegram id.** That is the allowlist: the bot answers this id
   and nobody else. Message @userinfobot (or @RawDataBot) and it replies with
   your id. `9122631700` is what the deploy uses today (the chat id of your
   private chat with the bot, which is your user id in a private chat), and it
   is checked below rather than assumed.

Nothing else. The model keys are the free provider keys already in use
(`NVIDIA_API_KEY`, `OPENROUTER_API_KEY`, ...); pass them in the same command
and they land in the env file:

    sudo SOLUS_GIT_TOKEN=... SOLUS_TG_TOKEN=... SOLUS_TG_USER_ID=... \
         NVIDIA_API_KEY=... OPENROUTER_API_KEY=... bash deploy/install.sh

Without a token or an id the preflight refuses to start the service, so a
half-configured box never sits there running and unreachable.

## The first message proves the allowlist

Send the bot one message, then:

    solus-ctl logs | grep 'telegram] stranger'

If the bot answers, the allowlist is right and that grep prints nothing. If it
stays silent, the log names the id that actually messaged:

    [telegram] stranger message from id=9122631700 at=2026-12-16 21:04:11 +0530 (not on the allowlist: ignored)

Nothing is ever sent back to that id - no reply, no pairing code - the line
carries the id and the time and never the message text. Put that id in
`/etc/solus/solus.env` as `SOLUS_TG_ALLOWED_USERS=` and
`sudo systemctl restart solus`, and it answers from then on.

## Is it alive

    solus-ctl health

    process:   up (pid 1234), data dir /var/lib/solus/data
    providers: 2/6 with a key (nim-main, nim-skills)
    telegram:  token set, allowlist 1, unknown senders silent, api ok (@yourbot), last poll 12s ago
    status:    ok

Exit 0 when the process holds its data-dir lock, at least one provider has its
key, and Telegram answers `getMe`. Exit 1 with one `problem:` line per issue.
It never prints a key or a token, only whether one is set.

- `solus-ctl check` - the same preflight systemd runs before every start.
- `solus-ctl smoke` - the first-run smoke test: a fake token, a stub Telegram
  API and a mocked model. One message in, one reply out, a stranger ignored.
  No network, no keys. Run it once on the box to prove the whole path.
- `solus-ctl logs` - `journalctl -u solus -f`. That is the log location.
- `solus-ctl restart` / `status`.

The after-install checklist, and how to run the tests and the rehearsal on
the box without mistaking it for the code: docs/VPS-READINESS.md.

## Where things live

| what | where |
| --- | --- |
| code, venv | `/opt/solus`, `/opt/solus/venv` |
| config | `/etc/solus/config.yaml` (0640, root:solus) |
| keys | `/etc/solus/solus.env` (0600, solus) - token and provider keys |
| memory, database, backups | `/var/lib/solus/data` |
| unit | `/etc/systemd/system/solus.service` (`Restart=always`, 5s) |
| logs | journald: `journalctl -u solus` |

The token is read from `SOLUS_TG_TOKEN` in the environment (systemd's
`EnvironmentFile`), else from `data/telegram.json` (what the app's onboarding
writes), else from a 0600 `data/telegram_token` file. It is never in
`config.yaml`, never in the repo, and never printed by `--check`, `--health` or
the logs.

## Restart on failure

`Restart=always`, `RestartSec=5`, `MemoryMax=350M`, and an `ExecStartPre`
preflight that stops a broken config from crash-looping. A second process
against the same data dir is refused by the lock, so a bad restart cannot
double-answer.

## Update and roll back

    sudo SOLUS_GIT_TOKEN=<pat> bash /opt/solus/deploy/install.sh     # update
    sudo git -C /opt/solus log --oneline -5                          # what is there
    sudo git -C /opt/solus reset --hard <older sha> && sudo systemctl restart solus

**It waits two minutes before it says done, and that is not a hang.** The last
step starts the agent, asks it to answer, waits `SOLUS_SOAK_SECONDS` (120 by
default), and asks again: a service that answers once and then wedges is not a
finished install. A re-run spends the same two minutes. Do not kill it because
it looks stuck - killing it is what leaves a half-finished install, and a re-run
is what finishes one:

- an install killed part-way leaves `install-manifest.txt` reading
  `# incomplete: this install stopped before its last step`, the previous
  revision still running, and `data/.previous-version` naming the build that was
  being replaced;
- running the same command again continues from there. It keeps the code, the
  venv and the data, and it will not restart a healthy service it finds already
  current.

`SOLUS_SOAK_SECONDS=0` skips the soak on a rehearsal box where there is no real
service to soak.

To run this whole path on a machine that has never had it before you touch the
VPS, `cd backend && python3 -m solus --rehearse` installs into a temp root,
answers a message and restarts; docs/REHEARSAL.md says exactly how to run it and
what it writes.

## The old doc

`docs/DEPLOY-VPS.md` is the long-form version of this (per-step commands, the
Nano sizing notes, why no browser on a 512 MB box). This file is the short
path; where they disagree, this one and `deploy/install.sh` win.
