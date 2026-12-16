# Closed and declined gaps

Rows that are not open work, and why, so a list cannot send someone to build
them again. A row here is either done (with the branch or the commit that did
it) or declined (with the reason, and who decided).

The open rows stay in `docs/GAP-LIST.md`. Nothing here is a gap: if a row moves
back to the gap list, it comes with the reason this entry was wrong.

## Closed

| Row | Lane | Closed by | What closed it |
|---|---|---|---|
| 8 Slash commands | D | `solus/compress-command` (bbfcbbc, ff2350b) | `/compress` compresses the chat's history on demand, archiving the originals first; `/goal` is the chat front door to the goals subsystem (set, list, stop). |

## Declined

| Row | Lane | Declined by | Why |
|---|---|---|---|
| Archived messages are not searchable | C | main, 12-16 | `store.archive_session` copies a compressed chat into `history_archive`, and nothing indexes that table, so a message that leaves the live chat is deliberately not findable. The archive exists to restore a conversation, not to search it. If search ever needs to reach archived messages, that is a new feature with its own row, not a bug in the one that moved the index. |
| 8 Slash commands - `/branch` | D | main, 12-16 | The word is not settled: a fork of the chat, a new topic that keeps the old one reachable, or a branch of the work in git. Each is a different model of how his conversations work, and picking one without him is a silent change to something he lives inside. Not to be built until he says which he means. |
