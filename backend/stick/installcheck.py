"""The install proves itself without asking him to answer.

An install that prints "Stick is running" has shown that a process started and
that a health read answered. It has not shown that the thing he talks to works:
that a message is received, answered, and recorded.

THE OLD CHECK ASKED HIM TO PROVE IT (main 12-17). It sent him a Telegram
message - "install check <hex>: reply with one short line so the installer
knows you can answer" - and waited 90 s for a turn that only his reply could
create. Unattended it could never pass, so every deploy ended by declaring a
working box unfinished, and it cost him a message each time.

THIS ONE IS SILENT, AND IT ASKS THE APP RATHER THAN ITS FILES. The app API on
loopback (appapi.py: HOST 127.0.0.1, PORT 8787, bearer token from the data
dir) has exactly one route that is the app's own inbound path: POST
/v1/message calls `app.handle`, the same handler every channel calls. So the
check posts one message and then reads the app's own record of what happened
to it - the answer in /v1/history, and the turn's turn_start/turn_end on
/v1/events carrying the msg_id that POST returned.

IT NEVER OPENS THE LIVE STORE. That open-and-close is what unlinked the
agent's -wal and -shm at 06:15:20 on 12-17; the app healed itself, and the
lesson is that a check which reads a live store is not a read-only check.

THE LOOPBACK LISTENER IS THE EXPECTED STATE (main 12-17): services.app_api is
on by default on his box from the second-factor work, so nothing here treats
an open 127.0.0.1:8787 as a fault, and nothing here turns the flag off.

Exit: 0 proven | 1 the app did not answer | 3 BLOCKED (nothing to prove with,
and BLOCKED is not FAIL - a store held by a live agent, or an API that is not
listening because the install has not turned it on, is the normal state of a
running box rather than a fault).
"""
from __future__ import annotations

import json
import os
import secrets
import time
import urllib.error
import urllib.request

HOST = "127.0.0.1"
PORT = 8787
# A CHECK A SLOW MODEL CAN FAIL IS MEASURING SPEED (main 12-18). A healthy
# turn on this box took 53 s end to end, 19 s of it chain hold before the
# turn even started, so 60 s per attempt turned a working box into a failed
# install on any slow day. 120 s leaves room for a real answer; the elapsed
# time is printed either way, so a slow box is visible without failing.
TIMEOUT = 120         # a turn is a model call; 120 s covers the chain hold
POLL = 1.0
# A CHECK THAT CRIES WOLF AFTER EVERY RESTART IS NOT A CHECK (main 12-18). The
# install runs this seconds after a restart, and the app is still warming: it
# failed with "no answer reached the record in 60s ... the turn did not finish"
# on a box where the operator posted a real message minutes later and got an
# answer in about two seconds. So the check waits for the app to say it is
# ready before it posts, and posts at most twice, and it reports what it
# waited for rather than only that it gave up.
READY_S = 60.0        # how long a just-restarted app may take to report ready
TRIES = 2             # the probe is posted at most this many times


def probe_text() -> str:
    """What the check posts. Short, harmless, unique to this run."""
    return "install check %s: answer with one short line" % secrets.token_hex(3)


def probe_client_id() -> str:
    """The id this probe is posted under, and it must be new every run.

    IT WAS A SLICE OF THE SENTENCE (main 12-18): "installcheck-" +
    text[-6:] took the last six characters of "...answer with one short
    line" - "t line", the same string every run - so every check after the
    first was answered 202 "deduped" with the id the first one had stored.
    Nothing was delivered, no turn started, and the installer reported a
    working box as unfinished. The random part was there, three bytes of
    it, in the middle of the text, which is not a place an id can be cut
    from.
    """
    return "installcheck-" + secrets.token_hex(6)


def token_for(data_dir: str) -> str:
    """The API's bearer token, or "" when the API has never run here.

    Read, never created: load_token() writes a fresh token when the file is
    missing, and a check that mints credentials as a side effect of measuring
    is not measuring.
    """
    try:
        with open(os.path.join(data_dir, "app_token"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _call(path: str, token: str, body: dict | None = None,
          base: str = "") -> dict:
    url = (base or f"http://{HOST}:{PORT}").rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method="POST" if data else "GET",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def _why(e: urllib.error.HTTPError) -> str:
    """The app's own words for a refusal, not only the status line.

    appapi answers a bad token with {"ok": false, "error": "bad token"}; the
    sentence that reaches the installer should carry that, because it names
    the thing to go and fix.
    """
    try:
        body = json.loads(e.read().decode("utf-8", "replace") or "{}")
    except (ValueError, OSError):
        return str(getattr(e, "reason", "") or "")
    return str(body.get("error") or body.get("detail")
               or getattr(e, "reason", "") or "")


def _refused(e: urllib.error.HTTPError) -> str:
    """The sentence for a refusal, wherever it lands: the token is the fault."""
    return ("the app answered %s to the token in app_token (%s): the token on "
            "this box is not the one the app is serving with, so the check "
            "cannot prove an answer until it is" % (e.code, _why(e)))


def _last_id(token: str, base: str) -> int:
    page = _call("/v1/history?limit=1", token, base=base)
    msgs = page.get("messages") or []
    return int(msgs[-1]["id"]) if msgs else 0


def evidence(cfg_path: str, timeout: float = TIMEOUT, base: str = "",
             sleep=time.sleep) -> tuple[int, str]:
    """Post one message through the app's own handler and wait for its answer.

    (0, the line to print) proven | (1, why) not answered | (3, why) BLOCKED.
    """
    from .config import load

    cfg = load(cfg_path)
    # THE PORT IS THE CONFIG'S, NOT THIS MODULE'S (12-17): the check hardcoded
    # 8787 and would have reported BLOCKED on a box whose services.app_port was
    # set to anything else, with the app answering perfectly on that port.
    port = int(getattr(cfg, "app_port", 0) or PORT)
    base = base or f"http://{HOST}:{port}"
    token = token_for(cfg.data_dir)
    if not token:
        return 3, ("the app API has no token on this box, so it has not been "
                   "served here: there is no inbound path to prove with "
                   "(services.app_api is expected to be on)")
    try:
        before = _last_id(token, base)
    except urllib.error.HTTPError as e:
        # A REFUSAL IS NOT A SILENCE (12-18). HTTPError subclasses URLError,
        # so a 401 used to land in the clause below and come back as "the app
        # API is not listening on ...": a reader on a box whose app was
        # running perfectly went to look at a process that never stopped.
        return 1, _refused(e)
    except (urllib.error.URLError, OSError) as e:
        return 3, ("the app API is not listening on %s (%s): with "
                   "services.app_api on it should be, so this is BLOCKED, "
                   "not a failed answer" % (base, type(e).__name__))
    # WAIT FOR READY, BOUNDED, AND SAY HOW LONG IT TOOK (main 12-18). Health
    # answering ok is the app saying its own store and loops are up; posting
    # before that is what measured a warming box as a broken one. A health
    # that never says ok is not a reason to skip the probe - the probe is the
    # real question - so this records the wait and carries on.
    ready_started = time.time()
    ready_after = None
    while time.time() - ready_started < READY_S:
        try:
            health = _call("/v1/health", token, base=base)
        except urllib.error.HTTPError as e:
            return 1, _refused(e)
        except (urllib.error.URLError, OSError, ValueError):
            sleep(POLL)
            continue
        if isinstance(health, dict) and health.get("ok"):
            ready_after = time.time() - ready_started
            break
        sleep(POLL)
    ready_said = ("" if ready_after is None
                  else " (the app reported ready after %.1fs)" % ready_after)

    # POSTED AT MOST TWICE, WITH THE CLOCK REPORTED (main 12-18): a turn that
    # was still warming when the first post went in has not failed, and the
    # operator's own message proved the box answers. The second post is the
    # retry; the numbers in the sentence are what makes a real failure readable
    # instead of one more "did not finish".
    msg_ids = []
    all_started = time.time()
    for attempt in range(1, TRIES + 1):
        text = probe_text()
        client_id = probe_client_id()
        try:
            posted = _call("/v1/message", token,
                           {"text": text, "client_id": client_id,
                            # A CHECK IS NOT A MESSAGE FROM HIM (main 12-18):
                            # without this the probe arrived as an ordinary
                            # inbound message, the model answered a sentence
                            # it was never meant to see, and his conversation
                            # carried the exchange. The app answers a check
                            # itself and says so in its own feed.
                            #
                            # THE CLIENT ID STAYS main's (12-19): this branch
                            # was first cut when the id was sliced out of the
                            # sentence, which made every run reuse one id and
                            # is the replay that 577dd4f7 replaced with a
                            # minted one. Re-cut rather than resolved, so the
                            # landed fix is not reverted by this side.
                            "check": True},
                           base=base)
        except urllib.error.HTTPError as e:
            # the same trap one line down: a refused post is not a generic
            # error
            return 1, _refused(e)
        except (urllib.error.URLError, OSError, ValueError) as e:
            return 1, ("the app refused the message (%s: %s)"
                       % (type(e).__name__, str(e)[:160]))
        msg_id = posted.get("msg_id")
        # THE ROW THE APP SAID IT WROTE (12-19): a check that passes on any
        # agent-authored row newer than its post is a check a worker's
        # sentence can pass - which is what happened on the deployed box. When
        # the app names its answer, only that row counts.
        answer_id = posted.get("answer_id")
        msg_ids.append(msg_id)
        if posted.get("deduped"):
            # A REPLAY IS NOT A PROOF (main 12-18). The app answered this
            # post as one it has already seen, so nothing was delivered and
            # no turn will ever start: waiting on it measures the dedupe
            # store, not the box. A failed check with a nameable cause, not
            # silence, and not a pass.
            return 1, ("the app treated this post as a replay under "
                       "client_id %s (msg_id %s) and delivered nothing, so "
                       "no turn was started: the id must be new for every "
                       "run" % (client_id, msg_id))
        started = time.time()
        while time.time() - started < timeout:
            try:
                page = _call("/v1/history?limit=10", token, base=base)
            except urllib.error.HTTPError as e:
                # a token revoked mid-run is a refusal, not a slow answer:
                # polling it for the whole timeout would report it as "did not
                # finish"
                return 1, _refused(e)
            except (urllib.error.URLError, OSError, ValueError):
                sleep(POLL)
                continue
            for m in page.get("messages") or []:
                if int(m.get("id") or 0) <= before:
                    continue
                # the history table's own vocabulary: an agent-authored row is
                # role "agent" (appapi.py emit -> app_history), not "assistant"
                if answer_id is not None:
                    # the app named the row; anything else in the record is
                    # somebody else's sentence, including a worker's
                    if int(m.get("id") or 0) != int(answer_id):
                        continue
                if m.get("role") in ("agent", "assistant") \
                        and (m.get("text") or "").strip():
                    again = ("" if attempt == 1 else
                             " (posted %d times: the first turn had not "
                             "finished)" % attempt)
                    return 0, ("it answered a message posted through its own "
                               "inbound handler: msg_id %s answered by history "
                               "id %s after %.1fs%s, and nothing was sent to "
                               "him%s" % (msg_id, m.get("id"),
                                          time.time() - all_started, again,
                                          ready_said))
            sleep(POLL)
        if attempt < TRIES:
            sleep(POLL)
    return 1, ("no answer reached the record in %.0fs across %d post(s) "
               "(msg_ids %s)%s: the turn did not finish"
               % (time.time() - all_started, len(msg_ids),
                  ", ".join(str(i) for i in msg_ids), ready_said))


def main(cfg_path: str) -> int:
    code, said = evidence(cfg_path)
    label = {0: "install check: ", 1: "install check FAILED: ",
             3: "install check BLOCKED: "}.get(code, "install check FAILED: ")
    print(label + said)
    return code


if __name__ == "__main__":       # pragma: no cover
    import sys
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "config.yaml"))
