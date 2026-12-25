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

Logs: `stick-ctl logs`. Health: `stick-ctl health`. Undo the last upgrade:
`sudo bash deploy/install-rust.sh --rollback`.

Replacing a Python install keeps `/etc/stick` and `/var/lib/stick`, and copies
the database to `data/backups/before-rust-*` first. To go back to Python, run
`sudo bash deploy/install.sh` again.

Deleting something that cannot be brought back needs an authenticator code, and
the code is typed on a web page. That needs `services.app_api: true` and a
`public_base_url` in `config.yaml`; without them such deletes are refused.
