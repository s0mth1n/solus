#!/usr/bin/env bash
# Build the stick binary in a Debian container, so it runs on ordinary servers
# whatever this machine is (a NixOS or newer-glibc build would not start there).
#   bash deploy/build-rust.sh [output-file]      (default: ./stick-linux)
# Then on the server: sudo bash deploy/install-rust.sh --binary stick-linux --secrets FILE
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$PWD/stick-linux}"
IMAGE="${STICK_BUILD_IMAGE:-rust:1-bullseye}"
SHA="$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || echo dev)"
tar -C "$REPO" --exclude=target -c rust | docker run --rm -i \
  -v stick-cargo-registry:/usr/local/cargo/registry -v stick-cargo-target:/target \
  -e CARGO_TARGET_DIR=/target -e STICK_BUILD_SHA="$SHA" "$IMAGE" sh -c \
  'set -e; mkdir /src && tar -x -C /src && cargo build --release --locked -p stick --manifest-path /src/rust/Cargo.toml 1>&2 && cat /target/release/stick' \
  > "$OUT.part"
chmod 0755 "$OUT.part" && mv "$OUT.part" "$OUT"
echo "built $OUT ($SHA)"
