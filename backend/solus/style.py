"""Reply style the owner wants, applied in code so it holds whatever the
model wrote (BEHAVIOUR-FROM-INS-CHATS G2, A4, P): no praise or eager
openers, no emoji unless he used one, no markdown headers or bold."""
import re

_OPENER = re.compile(
    r"^\s*(?:(?:great|good|excellent|fantastic|awesome|interesting|nice|"
    r"wonderful) (?:question|point|catch|idea)|absolutely|certainly|"
    r"of course|sure thing|sure|definitely|no problem|happy to help|"
    r"i'?d be happy to help|i'?d be glad to help|great|awesome|perfect)"
    r"\s*[!.,:\-]+\s*", re.I)
_EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF"
    "\U0000FE0F\U0000200D]")
_HEADER = re.compile(r"(?m)^\s{0,3}#{1,6}\s+")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def clean_reply(reply: str, user_text: str = "") -> str:
    out = reply or ""
    for _ in range(2):          # "Great question! Absolutely! ..."
        new = _OPENER.sub("", out, count=1)
        if new == out or not new.strip():
            break
        out = new
    if out and out[0].islower() and out is not reply:
        out = out[0].upper() + out[1:]
    if not _EMOJI.search(user_text or ""):
        out = _EMOJI.sub("", out)
    out = _HEADER.sub("", out)
    out = _BOLD.sub(r"\1", out)
    return re.sub(r"[ \t]+\n", "\n", out).strip() or (reply or "")
