"""The install proves itself: one real message, one real turn.

An install that prints "Solus is running" has shown that a process started and
that a health read answered. It has not shown that the thing he talks to works:
that a message he sends is received, answered, and recorded. Tonight that gap
was closed by hand, from outside, every time - and a box that started and could
not answer looked exactly like a box that worked.

So the install ends by sending one real message through the agent's own channel
and waiting for the turn it starts to finish. The evidence is the agent's own
record: the `turns` row for that message reaching 'answered'. Not a stub, not a
health line - the row the agent writes when it has actually answered him.

It fails loudly with the reason it has: the message could not be sent (and
what the API said), no turn was recorded for it, or a turn was recorded and
never finished. An install that cannot prove this is not a finished install.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.request

TIMEOUT = 90          # a turn is a model call; 90s is generous and bounded
POLL = 2.0


def probe_text() -> str:
    """What the install sends. Short, harmless, and unique to this run, so the
    turn it starts can be told apart from every other turn in the record."""
    return ("install check %s: reply with one short line so the installer "
            "knows you can answer" % secrets.token_hex(3))


def send(token: str, chat_id: int, text: str, api: str = "") -> tuple[bool, str]:
    """One Bot API sendMessage. (ok, what to say when it is not)."""
    base = (api or os.environ.get("SOLUS_TG_API")
            or "https://api.telegram.org").rstrip("/")
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"{base}/bot{token}/sendMessage", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            said = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        # TELEGRAM ANSWERS A BAD TOKEN WITH 401 AND A DESCRIPTION (main 12-16):
        # the status alone was the least informative sentence for the case that
        # matters most on his box, because the description was in the body and
        # the body was thrown away. Read it, and say it.
        try:
            said = json.loads(e.read().decode("utf-8", "replace") or "{}")
        except (ValueError, OSError):
            said = {}
        why = str(said.get("description") or "").strip()
        return False, ("the Bot API refused the message (HTTP %d)%s"
                       % (e.code, (": " + why[:160]) if why else ""))
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, f"the message could not be sent ({type(e).__name__}: {e})"
    if not said.get("ok"):
        return False, ("the Bot API refused the message: "
                       + str(said.get("description") or "no reason given")[:160])
    return True, ""


def turn_state(db_path: str, text: str) -> str:
    """The agent's own record for this message: '' when there is no row."""
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return ""
    try:
        row = con.execute(
            "SELECT stage FROM turns WHERE text = ? ORDER BY id DESC LIMIT 1",
            (text,)).fetchone()
    except sqlite3.Error:
        return ""
    finally:
        con.close()
    return str(row[0]) if row else ""


def evidence(cfg_path: str, timeout: float = TIMEOUT, api: str = "",
             sleep=time.sleep) -> tuple[bool, str]:
    """Send one real message and wait for its turn to be answered.

    (True, the line to print) or (False, the reason it could not be proven).
    """
    from .config import load

    cfg = load(cfg_path)
    token = cfg.telegram_token
    if not token:
        return False, ("there is no bot token on this box, so a real message "
                       "cannot be sent: set it in the env file and re-run")
    if not cfg.allowed_users:
        return False, ("no allowed user is configured, so there is nobody to "
                       "send the check from: set telegram.allowed_users")
    chat = int(cfg.allowed_users[0])
    text = probe_text()
    ok, why = send(token, chat, text, api=api)
    if not ok:
        return False, why
    db = os.path.join(cfg.data_dir, "solus.db")
    started = time.time()
    seen = ""
    while time.time() - started < timeout:
        seen = turn_state(db, text)
        if seen == "answered":
            return True, ("it answered a real message: the turn for %r is "
                          "recorded as answered after %.0fs"
                          % (text[:24] + "...", time.time() - started))
        sleep(POLL)
    if not seen:
        return False, ("the message was sent and no turn was recorded for it "
                       "in %.0fs: the agent is not receiving on that channel"
                       % timeout)
    return False, ("the message was received and its turn is still %r after "
                   "%.0fs: it never finished" % (seen, timeout))


def main(cfg_path: str) -> int:
    ok, said = evidence(cfg_path)
    print(("install check: " if ok else "install check FAILED: ") + said)
    return 0 if ok else 1


if __name__ == "__main__":       # pragma: no cover
    import sys
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "config.yaml"))
