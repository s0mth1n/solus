"""Outbound for the channels the app lists but does not run.

The Messaging page saves settings for every platform it shows, and only
Telegram has a gateway. That is honest for inbound - `runtime` says whether
something is listening - but it left the outbound half silent: a saved channel
that cannot send is a claim the page makes and the product does not keep, which
is what row 93 in docs/COMPARISON.md measures. Matrix and Microsoft Teams were
not even listed.

This module is the sending half for those two. A channel that is not set up
raises MessagingError naming the fields it is missing, and a channel that is
set up posts, with the platform's own status surfaced when it refuses. Nothing
saves silently and nothing pretends to have sent.

What is NOT here: inbound. No gateway listens for either channel, so `runtime`
stays False in messaging.py and the page keeps saying "saved" rather than
"connected". Sending without receiving is the smaller claim, and it is true.

Every request carries a timeout of its own. A channel that never answers must
not hang the turn that tried to use it - the same defect as a model call with
no bound of its own.
"""
from __future__ import annotations

import uuid

import httpx

from .messaging import MessagingError

TIMEOUT = httpx.Timeout(15.0, connect=10.0)

# what each channel needs before it can send at all
REQUIRED: dict[str, tuple] = {
    "matrix": ("homeserver", "access_token", "room_id"),
    "teams": ("webhook_url",),
}


def missing_fields(platform: str, values: dict) -> list:
    return [k for k in REQUIRED.get(platform, ())
            if not str(values.get(k) or "").strip()]


def _check(platform: str, values: dict) -> None:
    if platform not in REQUIRED:
        raise MessagingError(400, f"{platform} cannot send from this build: "
                                  "it has no outbound path")
    miss = missing_fields(platform, values)
    if miss:
        raise MessagingError(400, f"{platform} is not set up: "
                                  f"{', '.join(miss)} missing")


def _refused(platform: str, r: httpx.Response) -> MessagingError:
    return MessagingError(
        r.status_code, f"{platform} refused the message: HTTP {r.status_code}"
                       f" {str(r.text or '')[:120]}".strip())


async def send(messaging, platform: str, text: str, client=None):
    """Post one line to one channel. Raises MessagingError, never returns False."""
    values = messaging.values(platform)
    _check(platform, values)
    own = client is None
    c = client or httpx.AsyncClient(timeout=TIMEOUT)
    try:
        if platform == "teams":
            r = await c.post(values["webhook_url"], json={"text": text})
            if r.status_code >= 400:
                raise _refused(platform, r)
            return {"ok": True, "platform": platform}

        # matrix: the client-server API, one room message
        url = (values["homeserver"].rstrip("/")
               + "/_matrix/client/v3/rooms/"
               + httpx.URL(path=values["room_id"]).path.lstrip("/")
               + "/send/m.room.message/" + uuid.uuid4().hex)
        r = await c.put(url, headers={
            "Authorization": f"Bearer {values['access_token']}"},
            json={"msgtype": "m.text", "body": text})
        if r.status_code >= 400:
            raise _refused(platform, r)
        return {"ok": True, "platform": platform,
                "event_id": (r.json() or {}).get("event_id")}
    except httpx.HTTPError as e:
        # an unreachable channel is a failure he is told about, not a hang
        raise MessagingError(502, f"{platform} could not be reached: "
                                  f"{type(e).__name__}") from e
    finally:
        if own:
            await c.aclose()
