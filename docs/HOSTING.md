# Hosting

Status as of 2026-12-08. The owner has not picked a host yet.

## Current: phone-primary

Solus runs on the owner's phone (Termux) as the primary host. It works,
it costs nothing, and it goes down with the phone: battery, OS kills,
network. A cloud fallback is the open question this doc tracks.

## How the agent knows where it runs

Deployment is a posed fact, never an inference: the `deployment` value
in config.yaml is the only source the agent answers from, and when it
is empty the agent says "I don't know where I'm running" rather than
guessing from hostnames or environment clues. Set it when provisioning,
change it when migrating.

## Constraint

No-account options only. Keyed options are disqualified except the LLM
keys already in the owner's vault. "No card" beats "card on file".

## Candidates

| Host | State | Notes |
| --- | --- | --- |
| Altare (altare.gg) | **Candidate to try first** | Always-free container, no card. Their bot-hosting page lists Python Telegram polling, which is exactly Solus's shape. Young platform; the ToS allows suspension, so treat it as best-effort and keep the phone primary. |
| Serv00 | Application submitted, in manual review | Free tier, no card. Waiting on them. |
| ct8.pl | Auto-register full (at capacity) | Free tier. Retry when capacity opens. |
| Google e2-micro | The migration target | Always-free VM, but needs a card on file - the card floor. If a card ever goes in, this is where Solus moves. |
| Northflank | Caveated option | Free tier exists; caveats not yet fully checked. |
| Oracle | **Disqualified by the owner** | Do not propose again. |

## Order of attack

1. Try Altare first (zero card, right shape).
2. Serv00 if the review clears.
3. ct8.pl when capacity opens.
4. Google e2-micro the day a card is acceptable.

Whichever lands: set `deployment` in that host's config.yaml, keep the
phone config intact as the fallback, and update this doc.

## Restore from a backup

Every Sunday the weekly_backup job snapshots solus.db and the memory
files into data/backups/ (newest 4 kept) and sends the database to the
owner as a Telegram document. To restore by hand: stop Solus, replace
data/solus.db with one of those snapshots, start Solus. A boot that
finds a damaged database does this itself: it sets the damaged file
aside as solus.db.corrupt-<stamp>, restores the newest snapshot that
passes an integrity check, and tells the owner which backup came back.

## Devanagari PDFs (optional font)

PDFs with Devanagari text need Noto Sans Devanagari Regular (OFL). Solus
never downloads it on its own. Once, on the host:

    curl -L -o data/NotoSansDevanagari-Regular.ttf \
      https://github.com/googlefonts/noto-fonts/raw/main/hinted/ttf/NotoSansDevanagari/NotoSansDevanagari-Regular.ttf

or point SOLUS_DEVANAGARI_FONT at a copy. The file is used only if its
sha256 is 385e78e6359a9d88a0f243d53b1209d7548361ba2194e2b9ec779bcaa7e8949d
(`sha256sum` it). Without the font, PDFs build with Helvetica and
non-Latin-1 characters are mapped or dropped, with one log line.

## Voice replies (optional)

A voice note you send gets a voice note back (a long answer is a spoken
one-liner plus the full text). `/voice on|off|always` changes it. Speech
needs one of:

- `pip install edge-tts` on the host (free, no account; Solus never
  installs or downloads it), or
- a `"tts": {...}` provider block in config (OpenAI-compatible
  `/audio/speech`), only if you already hold a key.

With neither, replies stay text and `/voice` says so.
