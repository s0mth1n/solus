# File delivery

One path: a file the agent produces is registered (`file_done`, or a worker's
`files`), and `_deliver_files` puts it on Telegram as a document. What holds:

| what he sees | rule | where |
|---|---|---|
| the document's filename | `_display_name`: the name on disk is delivered exactly as it is, copy marker and "final" tail included - `notes (1).md`, `report final.pdf` and `plan (1).pdf` all keep their names, because that name is his. Only a junk stem (`output.pdf`, `8f3ac2d1.pdf`, `tmp_7f3a.pdf`, `untitled.pdf`, `report.pdf` from a worker's scratch) takes the task's title. The path on disk is never renamed | `_display_name`, `Telegram.send_document(name=...)` |
| the caption | the same readable name: a file message always carries its own text (an empty caption once arrived as the word "null") | `_deliver_files` |
| the line above it | `Attached: <names>.`, the file's gist, the worker's caveat, and any "Unverified: ..." the file carries at its end | `_deliver_inner`, `_file_limits_note` |
| one message per file | consecutive photos go as one album; documents go one by one. Never a zip he did not ask for | `_deliver_files` |

## When it cannot be sent

Each of these speaks; none goes quiet.

| shape | what he is told | where |
|---|---|---|
| gone before the send (deleted, cleaned scratch, a path that never landed) | "`<name>` isn't there any more, so it didn't go out." | `_deliver_files` |
| still being written (a download mid-flight) | "`<name>` is still downloading on my side." | `_final_size` |
| over Telegram's 50MB bot cap | the size, the cap, and that the file is still on our side | `_deliver_files` |
| deleted between the size check and the open | "disappeared while I was sending it" | `_deliver_files` |
| the channel refuses it | "Telegram refused `<name>`: `<its own description>`", plus that the file is still ours | `_attach_failed_line` |
| a photo whose send failed | "Couldn't attach `<name>`: Telegram wouldn't take it", and it is **not** counted as delivered | `_deliver_files`, `Telegram.send_photo` returns False |
| "send me that file" and the recorded files are gone | "The file from that task isn't on my side any more" | `_maybe_send_file` |

Rules kept: nothing outside the workspace is sent (`_internal_artifact`,
`_resolve_deliverable`), no path reaches a spoken line (`_no_paths`), and a
delivery that failed is not recorded as delivered (`task_mark_delivered` gets
only the files that landed).

The subprocess worker relays `{"kind": "doc", "name": ...}` so the name
survives the pipe (`workerd.LineTG`, `_relay_worker_event`).

Tests: `backend/tests/test_file_delivery.py` (every row above),
`backend/tests/test_name_kept.py` (a name he chose survives the delivery), plus
the existing delivery tests in `test_fixes.py`, `test_delegate_dedupe.py` and
`test_telegram_rich.py`.
