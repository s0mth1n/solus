# Deploy on a headless Linux VPS (Nano: 1 CPU / 512 MB)

Solus is one process: Telegram long polling in, free model providers out.
No app, no phone, no inbound port. This doc only prepares a host; it does
not sign up for or host anything.

## 1. Host packages
    sudo apt-get install -y python3 python3-venv git bubblewrap
`bubblewrap` gives each shell command a read-only host and no network. If
it is missing, Solus runs the shell with plain limits and says so in
`doctor`.

On 512 MB the host needs swap, or a pip install or a memory spike takes
the agent down with it:
    sudo fallocate -l 1G /swapfile && sudo chmod 600 /swapfile
    sudo mkswap /swapfile && sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

No browser on the Nano: an idle headless Chromium alone measures ~230 MB
(plus ~180 MB per isolated context, 12-09 PSS bench), which leaves no
safe room beside the agent. browser_contexts_max derives 0 from the
RAM and browser tools decline cleanly; jobs that need page interaction
report blocked naming the missing browser. Do not install Chromium
here.

## 2. Install
    sudo useradd -r -m -d /var/lib/solus solus
    sudo git clone https://github.com/s0mth1n/solus /opt/solus
    sudo python3 -m venv /opt/solus/venv
    sudo /opt/solus/venv/bin/pip install -r /opt/solus/backend/requirements.txt
    sudo mkdir -p /etc/solus && sudo cp /opt/solus/backend/config.example.yaml /etc/solus/config.yaml

## 3. Keys and config
    sudo cp /opt/solus/deploy/solus.env.example /etc/solus/solus.env
    sudo chmod 600 /etc/solus/solus.env && sudo chown solus /etc/solus/solus.env
Edit `/etc/solus/solus.env`: the BotFather token and the provider keys
(env names are in config.yaml `api_key_env`). In `/etc/solus/config.yaml`
set `data_dir: /var/lib/solus/data`, `telegram.enabled: true`, your
numeric Telegram id in `allowed_users`, `limits.workers: 2` for this
host size (in-process workers; the providers do the heavy lifting), and
`deployment: vps`.

## 4. Check, then run
    sudo -u solus env $(cat /etc/solus/solus.env | xargs) /opt/solus/venv/bin/python -m solus --check /etc/solus/config.yaml
`--check` exits 0 and prints "ok" when config parses, the token and at
least one provider key are set, the data dir is writable, and bubblewrap
state is known. Any problem prints one line and exits 1.

    sudo cp /opt/solus/deploy/solus.service /etc/systemd/system/
    sudo systemctl daemon-reload && sudo systemctl enable --now solus
    journalctl -u solus -f          # logs; "solus up" means polling started

systemd restarts it on a crash (5 s) and refuses to start when `--check`
fails. `MemoryMax=350M` plus the 1 GB swap keeps a 512 MB host
responsive; the agent idles around 150-250 MB.

## 5. Use it
Message the bot on Telegram from an allowed account. Chat, memory,
workers with reports, reminders and tools all run in this one process.
Update: `sudo -u solus git -C /opt/solus pull && sudo systemctl restart solus`.
Backups: data/backups (weekly, also sent to you in Telegram). Restore
steps are in HOSTING.md.

## Sandbox is required in production

Run the cloud profile with `SOLUS_REQUIRE_SANDBOX=1`. The path guardrail in
`solus/shellrun.py` (confine / confine_cmd) is a guardrail, not the boundary:
it refuses traversals, symlinks out of his folder, variable-built paths, writes
to system roots and the bare root, and it cannot confine an arbitrary
interpreter (`python3 -c "open(chr(47)+chr(101)).read()"` passes it). The
boundary is bwrap. An instance without bwrap is a development instance, and the
app refuses to start unsandboxed when this is set.

Secrets at rest: data/secrets.json is encrypted with data/secrets.key
(0600). Back the key up with the data dir or the stored secrets are
unreadable after a restore; never copy the key into the repo, a chat or a
snapshot you share. `solus doctor` flags either file if its mode loosens; `python -m solus doctor /etc/solus/config.yaml --fix` puts the mode back (0600) along with the data folder's (0700), and clears a stale `solus.pid` left by a killed process.
