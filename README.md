# solus

Solus: a personal agent. Pure chat: Telegram is the only interface. <!--claim: telegram_only | code=solus/messaging.py::telegram -->
Runs always-on on a headless Linux VPS (1 core / 2 GB design envelope).
Deploy is one command: `deploy/install.sh`, documented in **DEPLOY.md**. <!--claim: one_command_deploy | file=deploy/install.sh | file=DEPLOY.md -->
Free model providers only (NVIDIA NIM, OpenRouter free tiers), zero cost,
everything configurable in config.yaml.

Health, preflight and the first-run smoke test ship with it:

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
