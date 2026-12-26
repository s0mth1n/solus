# Stick

A personal agent that lives on a small VPS and talks to you on Telegram. It
remembers you across sessions, runs work in the background and reports back,
and reaches your mail, calendar, drive, documents and a real browser when a
task needs them. One process, one owner, free model tiers first. Written in
Rust: one binary, about 22 MB of memory when idle.

What it is meant to be: [docs/VISION.md](docs/VISION.md). What works, what is
only code-tested and what is missing: [rust/STATUS.md](rust/STATUS.md). It has
not yet been run against real Telegram on a server.

## Install

On any machine with Docker, build the binary; then copy it and `deploy/` to the
server and run the installer. Steps: [DEPLOY.md](DEPLOY.md).

    bash deploy/build-rust.sh stick-linux
    sudo bash deploy/install-rust.sh --binary stick-linux --secrets /root/stick-secrets

## Work on it

    cd rust && cargo test

Settings: [config.example.yaml](config.example.yaml). Outside tool servers:
[mcp.example.json](mcp.example.json).

## Layout

- `rust/` the agent.
- `deploy/` the build script, installer, systemd unit and log rotation.
- `docs/` design documents. Many were written for the Python version this
  replaced; its last state is the branch `python-final`.
- `android/` the old phone app, kept for reference. It embedded the Python
  agent, so it builds only from `python-final`.

## Limits

- **One owner.** No accounts and no isolation between users.
- **The shell is only contained with `bubblewrap`.** With
  `STICK_REQUIRE_SANDBOX=1` it refuses to run without it.
- **Free model tiers have ceilings.** It fails over and says when it cannot
  reach a model.

Where the code came from: [PROVENANCE.md](PROVENANCE.md). Licence:
[LICENSE](LICENSE).
