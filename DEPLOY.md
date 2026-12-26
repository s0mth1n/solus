# Deploying the Rust stick (Telegram)

Build on any machine with Docker (the server needs no Rust):

    bash deploy/build-rust.sh stick-linux

Copy `stick-linux` and this repository's `deploy/` folder to the server, write a
secrets file there, and install:

    cat > /root/stick-secrets <<'S'
    STICK_TG_TOKEN=<token from BotFather>
    STICK_TG_USER_ID=<your numeric Telegram id>
    OPENROUTER_API_KEY=<key>
    S
    chmod 600 /root/stick-secrets
    sudo bash deploy/install-rust.sh --binary stick-linux --secrets /root/stick-secrets

`STICK_TG_USER_ID` may be left out. The bot then answers nobody: it waits for a
one-time code, which `sudo stick-ctl health` and `sudo stick-ctl logs` show.
Send it to your bot in a private chat and you are its owner; it then asks a few
questions. A code lasts an hour and is replaced after that. To pair again,
delete `/var/lib/stick/data/owner.json` and restart.

Logs: `stick-ctl logs`. Health: `stick-ctl health`. Undo the last upgrade:
`sudo bash deploy/install-rust.sh --rollback`.

## Updating from the chat

Ask Stick to update itself. It shows a card with the exact commands, and after
your yes a small root service (`stick-update`) pulls the source and runs the
installer, then Stick tells you which version it is on. Stick itself cannot
write its own program.

This is set up only when the folder you install from is a git checkout owned by
root that nobody else can write to, and `cargo` is on the server (the update
builds there). Otherwise update by hand: `git pull`, then
`sudo bash deploy/install-rust.sh --upgrade`. A private repository also needs
git credentials for root.

Replacing an older Python install keeps `/etc/stick` and `/var/lib/stick`, and copies
the database to `data/backups/before-rust-*` first. To go back, run the
installer from the `python-final` branch.

Deleting something that cannot be brought back needs an authenticator code, and
the code is typed on a web page. That needs `services.app_api: true` and a
`public_base_url` in `config.yaml`; without them such deletes are refused.

## Optional: voice, pictures, speech

These are off until the matching setting exists. Stick says so when asked to
use one.

- **Voice notes from you**: add `GROQ_API_KEY` or `OPENAI_API_KEY` to the
  secrets file.
- **Pictures**: needs a provider in `config.yaml` with `vision: true`
  (`config.example.yaml` has `nim-vision`, which needs its own key).
- **Spoken replies**: set `voice.tts_base_url`, `voice.tts_key_env` and, if the
  endpoint needs it, `voice.tts_model`.

Files you send (up to 20 MB) are kept in `data/inbox/`.

## Optional: clicking through web pages

Install Chromium on the server before (or re-run the installer after). With at
least 2 GB of RAM the installer raises the service's memory cap to 1.2 GB for
it. Without Chromium, pages can still be read.

## Optional: webhooks, file links, home devices

- **Webhooks**: set `STICK_HOOK_SECRET` in the secrets file. Stick then takes
  signed `POST /hook/<name>` deliveries on `127.0.0.1:8791` and starts a job for
  each burst; put your TLS proxy in front of it.
- **Files over 50 MB**: with `services.app_api: true` and a `public_base_url`
  that proxies to the app port, Stick sends a link that works for an hour.
- **Home devices**: the `home:` section of `config.yaml` (Home Assistant). Every
  change asks you first.
