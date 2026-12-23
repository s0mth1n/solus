"""WhatsApp onboarding: the Meta fields, asked in chat and checked before saved.

Ported from Hermes `plugins/platforms/whatsapp_cloud/setup_wizard.py`
(NousResearch/hermes-agent, read 2026-12-17 at f19ebcf4). What travels is the
field-shape validation and the reason each wrong shape is wrong: the phone
number ID is not the phone number, a Meta access token starts with EAA and is
not an OpenAI/Slack/GitHub key, the app secret is exactly 32 hex characters,
and the allowlist is stripped of '+', spaces and dashes before it is stored.
Hermes asks these on a terminal; Stick asks one per chat message, so the
prompts and the readline loop stay there and only the checks come here.

What Hermes does that this does not: it also collects the App ID and WABA ID
as optional extras, and it prints follow-up instructions for the tunnel, the
gateway and Meta's webhook dashboard. The two IDs are not read by Stick's
webhook (it keys on the phone number id and verifies the signature), so they
are not asked; the follow-up lines are in FOLLOW_UP.
"""
from __future__ import annotations

import re
import secrets

# Hermes: _validate_phone_number_id. A phone number is 10-12 digits and the
# Phone Number ID is 13-18, which is what makes the mix-up detectable at all.
_PHONE_NUMBER_ID = re.compile(r"^[0-9]+$")

# Hermes: _FOREIGN_TOKEN_PREFIXES, kept in the same order so the first match
# wins and the message names the thing he actually pasted.
_FOREIGN = (
    (("sk-",), "That is an OpenAI key, not a Meta WhatsApp access token."),
    (("xoxb-", "xoxp-"), "That is a Slack token, not a Meta WhatsApp access "
                         "token."),
    (("ghp_", "gho_"), "That is a GitHub token, not a Meta WhatsApp access "
                       "token."),
)

STEPS = ("phone_number_id", "access_token", "app_secret", "numbers")

FOLLOW_UP = (
    "Two things this cannot do from here, and Meta's dashboard is where they "
    "happen: point the webhook at this box (the URL is your TLS proxy plus "
    "/webhook, and the verify token above is what Meta echoes back), and "
    "subscribe the app to the messages field. Until both are done the box is "
    "up and the webhook refuses every POST, which is the safe way round.")


def validate_phone_number_id(value: str) -> tuple[bool, str]:
    """(ok, reason). The peer's checks, in its order."""
    s = (value or "").strip()
    if not s:
        return False, "The Phone Number ID is required."
    if not _PHONE_NUMBER_ID.match(s):
        return False, ("The Phone Number ID is numeric: no '+', no spaces, "
                       "no dashes.")
    if 10 <= len(s) <= 12:
        return False, ("That looks like the phone number itself. I need the "
                       "Phone Number ID instead: Meta's own id for the "
                       "number, 13 to 18 digits, on the API Setup page just "
                       "below the 'From' dropdown.")
    if len(s) < 13:
        return False, "That looks too short for a Phone Number ID (13-18 digits)."
    if len(s) > 20:
        return False, "That looks too long for a Phone Number ID (13-18 digits)."
    return True, ""


def validate_access_token(value: str) -> tuple[bool, str]:
    s = (value or "").strip()
    if not s:
        return False, "The access token is required."
    for prefixes, reason in _FOREIGN:
        if s.startswith(prefixes):
            return False, reason
    if not s.startswith("EAA"):
        return False, ("Meta WhatsApp access tokens start with EAA. Check you "
                       "copied the one from API Setup, not some other key.")
    if len(s) < 100:
        return False, f"That token looks too short ({len(s)} characters)."
    return True, ""


def validate_app_secret(value: str) -> tuple[bool, str]:
    s = (value or "").strip()
    if not s:
        return False, "The app secret is required."
    if not re.fullmatch(r"[0-9a-fA-F]+", s):
        return False, ("The app secret is hex: digits and the letters a to f "
                       "only. It is the 'App secret' on Settings, Basic, not "
                       "another token.")
    if len(s) != 32:
        return False, f"The app secret is exactly 32 hex characters (that is {len(s)})."
    return True, ""


def normalise_numbers(value: str) -> str:
    """The peer strips '+', spaces and dashes from each entry; the store keeps
    the numbers comma separated."""
    parts = [re.sub(r"[\s\-+]", "", p) for p in (value or "").split(",")]
    return ",".join(p for p in parts if p)


def new_verify_token() -> str:
    return secrets.token_urlsafe(32)


def question(st: dict) -> str:
    """The next WhatsApp question, or "" when every field is in hand."""
    if not st.get("wa_phone_number_id"):
        return ("WhatsApp needs three values from Meta. First the Phone "
                "Number ID: on the API Setup page, under the 'From' "
                "dropdown. It is the id, 13 to 18 digits, not the phone "
                "number.")
    if not st.get("wa_access_token"):
        return ("Now the access token. Meta's start with EAA. A temporary one "
                "from API Setup lasts a day; a System User token does not "
                "expire.")
    if not st.get("wa_app_secret"):
        return ("Now the app secret: Settings, Basic, 'App secret'. 32 hex "
                "characters. Without it the webhook refuses every message, so "
                "I will not turn the channel on without it.")
    if not st.get("wa_numbers"):
        return ("Which numbers may talk to it? Send them with the country "
                "code, comma separated. I will strip the '+', spaces and "
                "dashes.")
    return ""


def take(st: dict, text: str) -> tuple[str, bool]:
    """One answer. Returns (reply, done). The state dict is mutated in place,
    so a restart resumes at the same question, as the rest of setup does."""
    t = (text or "").strip()
    if not st.get("wa_phone_number_id"):
        ok, why = validate_phone_number_id(t)
        if not ok:
            return why, False
        st["wa_phone_number_id"] = t
        return question(st), False
    if not st.get("wa_access_token"):
        ok, why = validate_access_token(t)
        if not ok:
            return why, False
        st["wa_access_token"] = t
        return question(st), False
    if not st.get("wa_app_secret"):
        ok, why = validate_app_secret(t)
        if not ok:
            return why, False
        st["wa_app_secret"] = t
        return question(st), False
    if not st.get("wa_numbers"):
        nums = normalise_numbers(t)
        if not nums:
            return ("I need at least one number with its country code, or "
                    "the channel stays off."), False
        st["wa_numbers"] = nums
        st["wa_verify_token"] = new_verify_token()
        return ("Saved. The webhook verify token is " + st["wa_verify_token"]
                + " - copy it now, into Meta's webhook dialog, because I will "
                "not print it again.\n\n" + FOLLOW_UP), True
    return "", True


def fields(st: dict) -> dict:
    """What the messaging store keeps, keyed as its WhatsApp entry expects."""
    return {
        "phone_number_id": st.get("wa_phone_number_id") or "",
        "access_token": st.get("wa_access_token") or "",
        "app_secret": st.get("wa_app_secret") or "",
        "verify_token": st.get("wa_verify_token") or "",
        "allowed_numbers": st.get("wa_numbers") or "",
    }
