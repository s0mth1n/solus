# WhatsApp (Meta Cloud API)

Status 2026-12-16: the channel is built and tested, and it is **off until the
three credentials exist**. Nothing here needs code. The day the values below
are in the secret store and `whatsapp.enabled` is true, the channel starts.

## What the channel is

A transport, not a second agent. A verified webhook becomes the same `item`
the Telegram poller produces (text, `photo_file_id`, `voice_file_id`,
`document_file_id`, `callback_id`) and goes to `agent.handle`, the shared
front door. Burst merge, fragment stitching, the claim guard, memory, workers,
approvals and every reply rule are the code that already runs for Telegram.
`solus/whatsapp.py` is the only new file; `agent.py` gets two small blocks
(build the channel, run its listener) and the transport wrapper.

Media goes where Telegram's media goes: an image to the vision lane, a voice
note to ASR, a document to `docread`.

## What he has to create at Meta

1. A **Meta app** at developers.facebook.com with the **WhatsApp** product
   added. A Meta developer account is needed; the app can stay in development
   mode for his own number, but production use wants business verification.
2. A **dedicated phone number** for the bot. It cannot be a number that is
   already on WhatsApp (his personal one is), and it cannot be a number on
   another WhatsApp account. A spare SIM or a virtual number works.
3. **The webhook URL**: an HTTPS address Meta can reach. The box listens on
   loopback (`127.0.0.1:8790` by default), so something has to publish it -
   a free Cloudflare Tunnel, or Caddy with a domain in front. The URL is
   `https://<host>/webhook`.
4. **A verify token**: any string he makes up. He types the same string into
   Meta's webhook setup and into `SOLUS_WA_VERIFY_TOKEN`; Meta sends it back
   on the subscription check and the channel refuses a mismatch.

## The three values that go in the secret store

| value | where Meta shows it | env name |
|---|---|---|
| Phone number ID | WhatsApp > API Setup | `SOLUS_WA_PHONE_NUMBER_ID` |
| Access token | API Setup (a temporary 24h one is shown first; make a **permanent** one through a System User) | `SOLUS_WA_ACCESS_TOKEN` |
| App secret | App settings > Basic | `SOLUS_WA_APP_SECRET` |

Put them in `/etc/solus/solus.env` (the systemd EnvironmentFile, 0600) or in
the app's Messaging page (data/messaging.json, 0600, write-only fields). Never
in `config.yaml`, never in the repo, never in chat. `solus-ctl health` prints
`set` or `missing` per field and never a value.

The allowlist is the owner's numbers, E.164, from `config.yaml`
`whatsapp.allowed_numbers`, `SOLUS_WA_ALLOWED_NUMBERS`, or the Messaging page.
An unknown number gets nothing and one log line with the number and the time,
never the text - the same shape as Telegram's stranger line.

## What will not work until then

- `whatsapp.enabled: true` with any of the three missing: the channel does
  not start, one line says which are missing, and Solus runs exactly as it
  did. Nothing crashes, nothing is dropped silently, Telegram is unaffected.
- No allowlist: same - the channel does not start, because every sender would
  be a stranger and every message would be dropped.
- Meta's subscription check fails (403) until the verify token matches.

## Limits worth knowing before he pays for a number

- **The 24-hour window.** Cloud API allows a free-form reply only within 24
  hours of the person's last message. A reminder or a worker report that lands
  later needs a pre-approved **template** message, which is a separate Meta
  approval and not built here. Inside the window everything works; outside it
  the send fails and is logged. Telegram has no such window, which is why
  Telegram stays the default channel when both are on.
- **One owner, one number.** The allowlist can hold several numbers, but the
  agent is a single-chat agent: the reply goes to the number whose turn it is
  answering, and a background report (worker result, reminder) goes to the
  number that last wrote.
- **Formatting.** Cloud API has no markdown: a reply goes out in its own
  small markup (**bold** becomes *bold*, a heading loses its hashes, a
  link keeps its label and URL). Long replies split on the same rules as
  every other door (solus/msgshape.py): paragraphs, then lines, then list
  items, then sentences, then words, never inside a URL or a code fence.
- **No typing indicator, no reactions, no edits** in the Cloud API shape used
  here. Approvals still work: up to three short buttons are sent as real
  reply buttons, and a tap takes the same callback path a Telegram tap takes.
- **Meta's free allowance** covers a limited number of conversations a month
  and anything beyond is paid. That is his call, not the code's; the channel
  is zero-cost only inside the free tier.

## One conversation, two doors

Both channels are one conversation with one memory: every message, whichever
door it came in through, is stored under the same chat session and answered by
the same front door. The channel a reply leaves on is decided at send time:

- a turn is answered on the door it came in through;
- a worker result, a reminder or an approval card raised while a turn runs
  goes to the door he used most recently (`last_channel` in the store, set by
  the front door itself), not to the door the ask used;
- a result is delivered once - the task row marks it delivered, so a second
  door never gets a copy;
- an approval card raised on one door is answered on the other: a WhatsApp
  button tap takes the same callback path a Telegram tap takes, and the
  approval latches on first answer. A repeated tap cannot grant twice; on
  WhatsApp it is silent, because there is no toast and the card already reads
  Approved;
- the ack/result/edit rules are the same: both transports run every string
  through `outgoing_text` and the redaction pass. WhatsApp cannot rewrite a
  message, so an edit (a milestone line closing, a card resolving) is sent as
  its own message, once, and only when the words actually changed.
- with WhatsApp off - the default - none of this is installed and Telegram is
  exactly as it was.

Ids do not collide: a WhatsApp message id lives above 2,000,000,000, so it can
never look like the Telegram message with the same number, and redelivery is
deduped on Meta's `wamid` instead of Telegram's id table.

## How it runs

```
config.yaml:  whatsapp.enabled: true
              whatsapp.allowed_numbers: ["+91..."]
env file:     the three values (+ verify token)
```

`python -m solus --check` prints the number of allowlist entries parsed and
the webhook address, and fails the preflight when a credential is missing.
`python -m solus --health` adds a `whatsapp` block: credentials set or
missing, allowlist size, webhook address, and how long since Meta last
reached it. Boot logs one line: `[whatsapp] ready: N number(s) allowed` or
`[whatsapp] not started: missing ...`.

The webhook answers Meta within five seconds and runs the turn afterwards, so
a slow model never makes Meta retry. A redelivered message (same `wamid`) is
dropped by the same `seen_messages` dedupe Telegram uses, across restarts.

## Tests

`backend/tests/test_whatsapp.py` runs the channel against a fake Cloud API
over a real socket: a verified message becomes a turn, a bad signature is
refused, an unknown sender is ignored and logged without its text, image /
voice / document each reach the same handler keys Telegram sets, a
redelivery makes one turn, the subscription handshake echoes the challenge,
a failed send is retried with backoff and a permanent failure is logged rather
than raised, a WhatsApp turn is answered on WhatsApp while a Telegram turn is
not, media is downloaded through the Graph API, and no credentials (or no
allowlist) means no channel.
