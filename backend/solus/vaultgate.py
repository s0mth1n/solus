"""A saved item used on a site it is not saved for (issue 100, piece 1).

Before this, a fill of an item saved for https://a.example on
https://b.example was refused outright (secrets.resolve_origin). Now the
refusal can be answered by the owner: the first fill opens ONE ordinary
consent gate (consent.open_gate kind "approve" - the same /c/ page, ledger and
fail-closed TTL every other approval uses, not a second mechanism) naming the
item and the target origin, sends him its one-time link, and types nothing.
His tap offers:

  * Allow once - this single use of this item on this origin goes through.
    The approved gate is consumed by the next fill (consent.consume, single
    use) and nothing about it is remembered: a third fill asks again.
  * Always allow - the origin is stored on the item as a granted origin
    (secrets.grant_origin), visible in the vault listing and revocable
    (browser_vault action=revoke). Later fills on it need no tap, and each one
    writes a "used" ledger row against the gate that granted it.
  * Deny - nothing is typed.

Every answer and every use is a ledger row with item=, origin= and choice=,
and the row's ts is when.

This lives apart from secrets.py so that module stays free of a consent
import (consent already imports secrets). The agent installs the notifier at
boot (set_notifier), the way the app API installs consent's factor verifier;
a process with no notifier cannot send a link, so it opens no gate and says
so rather than promising one.

Nothing the model sees - an error, a tool result - ever carries the link,
its token or the value: the agent's own browser must never be handed the
page that approves it.
"""
from __future__ import annotations

import time

from . import consent, secrets

# async (text, *, name, gate) -> bool: True when the line reached the owner.
_notifier = None


def set_notifier(fn) -> None:
    """Install how this process tells the owner about a vault link. None
    means it cannot, and value_for then refuses without opening a gate."""
    global _notifier
    _notifier = fn


def digest(name: str, origin: str) -> str:
    """What one vault-use approval is bound to: this item on this origin."""
    return consent.action_digest("vault_use", name, origin)


def _norm(origin) -> str:
    return str(origin or "").strip().rstrip("/").lower()


def _granted_gate(name: str, origin: str) -> str:
    for g in secrets.granted_of(name):
        if g.get("origin") == origin:
            return str(g.get("gate") or "")
    return ""


async def value_for(name: str, origin: str) -> str:
    """The value of NAME for a fill on ORIGIN, or a SecretError whose text is
    safe to show the model (never the value, never the link or its token).

    Saved-for or always-allowed origin: the value. Otherwise an approved,
    unused one-time answer for exactly this pair is consumed and the value is
    returned; failing that a gate is opened (or one already open is named)
    and nothing is typed."""
    origin = _norm(origin)
    if not origin:
        raise secrets.SecretError(
            "this page has no http(s) origin, so a saved credential cannot "
            "be bound to it")
    try:
        value = secrets.resolve_origin(name, origin)
    except secrets.NotBoundError as e:
        miss = e
    else:
        if origin not in secrets.origins_of(name):
            # a use under a stored grant is still a use: one row each time
            try:
                consent.note(_granted_gate(name, origin), "used", "always",
                             consent.vault_reason(name, origin, "always"))
            except Exception:              # noqa: BLE001 - never block a fill
                pass                       # its own permission allows
        return value

    if not consent.configured():
        raise secrets.SecretError(
            f"{miss} Approvals are not set up on this box, so no link to "
            "allow it here can be sent, and nothing was typed.")
    want = digest(name, origin)
    gates = consent.gates_for(want)

    # b. he already tapped Allow once for exactly this pair: spend it
    for g in gates:
        if not consent.is_vault_use(g) or g.get("state") != consent.APPROVED:
            continue
        if str(g.get("choice") or "once") not in ("once", "session"):
            continue
        if consent.consume(str(g["id"]), want,
                           reason=consent.vault_reason(name, origin, "once"),
                           decision="once"):
            return secrets.approved_value(name)

    # a fresh No stands: the newest answer for this pair was Deny and its
    # link's time has not run out, so he is not asked again straight away
    if gates and consent.is_vault_use(gates[0]) \
            and gates[0].get("state") == consent.DENIED \
            and time.time() < float(gates[0].get("expires_at") or 0):
        raise secrets.SecretError(
            f"{miss} The owner denied filling {name} on {origin}, so nothing "
            "was typed and no new link was sent. Ask him before trying "
            "again.")

    # c. a link is already out for this pair: do not send a second one
    for g in gates:
        if consent.is_vault_use(g) and g.get("state") == consent.OPEN:
            raise secrets.SecretError(
                f"{miss} A link to allow {name} on {origin} is already "
                "waiting for the owner, so nothing was typed. Run the same "
                "fill again after he taps Allow.")

    # d. no way to reach him: say so, never promise a link that does not exist
    if not consent.base_url():
        raise secrets.SecretError(
            f"{miss} No approval link can be sent from this box "
            "(public_base_url is empty), so nothing was typed.")
    fn = _notifier
    if fn is None:
        raise secrets.SecretError(
            f"{miss} No approval link can be sent from here (nothing is set "
            "up to send it to the owner), so nothing was typed.")

    # e. open one gate and send him its link
    saved = ", ".join(secrets.origins_of(name)) or "no site"
    kind = secrets.kind_of(name)
    summary = (f"Fill the saved {kind} {name} on {origin}. It is saved for "
               f"{saved}, not for {origin}.")
    try:
        g = consent.open_gate("approve", summary, digest=want, card="",
                              risk="high", secret_name=name, hosts=[origin])
    except Exception as e:                 # noqa: BLE001 - said, not hidden
        raise secrets.SecretError(
            f"{miss} The approval link could not be made "
            f"({type(e).__name__}), so nothing was typed.")
    link = str(g.get("link") or "")
    if not link:
        consent.expire(str(g["id"]))
        raise secrets.SecretError(
            f"{miss} No approval link can be sent from this box "
            "(public_base_url is empty), so nothing was typed.")
    mins = max(1, int((float(g.get("expires_at") or 0) - time.time()) // 60))
    text = (f"{name} is saved for {saved}, and a fill was asked on "
            f"{origin}.\n{link}\nAllow once lets this one fill through; "
            f"Always allow adds {origin} to {name} until you revoke it. The "
            f"link works once and expires in {mins} min. Nothing is typed "
            "until you answer.")
    sent = False
    try:
        sent = bool(await fn(text, name=name, gate=str(g["id"])))
    except Exception:                      # noqa: BLE001 - a failed send
        sent = False
    if not sent:
        # the link never reached him, so it must not hold the pair either
        consent.expire(str(g["id"]))
        raise secrets.SecretError(
            f"{miss} The link to allow it here could not be sent to the "
            "owner, so nothing was sent and nothing was typed.")
    raise secrets.SecretError(
        f"{miss} A one-time link to allow it here was sent to the owner; "
        "nothing was typed. Run the same fill again after he taps Allow.")
