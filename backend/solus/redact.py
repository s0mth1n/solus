"""Secret scrubbing for anything that reaches the model or the logs.

Idea: picoclaw's sensitive-data filtering (MIT). Implementation original.
Tool output can surface keys from .env files, command lines, or fetched
pages. The model does not need them and the logs must never hold them.
"""

from __future__ import annotations

import json
import os
import re

# --- THE ASSIGNMENT JUDGEMENT (ported 12-17 from NousResearch/hermes-agent,
# agent/redact.py at main: _should_redact_assignment and
# _looks_like_opaque_credential. The vocabulary is theirs, the regexes ours.
# BOTH password rules in this file call it - the one in _PATTERNS and the one
# in _CRED_CLASSES - because the rule used to exist twice and gating one left
# the other mangling prose.)
# THE SEPARATOR IS PART OF THE KEY (12-18): "passwd: 'x1'" reached the
# judgement as the label "passwd: '" and the trailing ':' was not a boundary,
# so a quoted password in a config dump was not masked while "password=abc"
# was. The boundary now accepts the separators and the opening quote, which is
# what a key looks like when it is followed by its value.
_PW_KEYWORD = re.compile(
    r"(?i)(?:^|[_.\- ])(?:password|passwd|passphrase|pass|pwd)"
    r"(?:$|[_.\- :=])")
_KEY_KEYWORD = re.compile(
    r"(?i)(?:^|[_.\- ])(?:key|token|secret|credential|auth|bearer|session)"
    r"(?:$|[_.\- :=])")
_STRONG_KEYWORD = re.compile(
    r"(?i)(?:signing[_-]?key|private[_-]?key|secret|credential|auth|bearer)")
_GLUED_ENV = re.compile(r"(?i)^(?:PGPASSWORD|MYSQL_PWD|SSHPASS)$")
_CONFIG_LITERALS = frozenset(
    {"true", "false", "yes", "no", "on", "off", "null", "none"})
_ENV_LOOKUP_VALUE = re.compile(
    r"^(?:os\.(?:getenv|environ)|process\.env|\$ENV\{)")
_PATH_OR_VAR_VALUE = re.compile(
    r"^(?:\$[A-Za-z_]\w*(?:/[\w./@+-]*)?|~?/[\w./@+-]*)$")
_CALL_VALUE = re.compile(r"^[\w.]+\(|^[\w.]+\(.*\)?$")
_NAME_VALUE = re.compile(r"^[A-Z][A-Z0-9]*_[A-Z0-9_]+$")
# A QUERY STRING IS NOT ONE VALUE (12-18): the unquoted alternative stopped at
# whitespace, a comma, a semicolon or a paren, so ?key=<value>&n=1 matched the
# whole tail as the value and the substitution - which rebuilds "key=[redacted]"
# from the match - dropped "&n=1" with it. Redacting a pagination key is fine;
# eating the rest of the URL makes the log useless to whoever debugs with it.
# A URL-encoded & is %26, so a real value never contains a bare one.
_ASSIGN_EQ = re.compile(
    r"(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,60})\s*=\s*"
    r"(?P<val>\"[^\"\n]{1,200}\"|'[^'\n]{1,200}'|[^\s,;)&#]{1,200})")
_ASSIGN_COLON = re.compile(
    r"(?P<kq>[\"'])(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,60})(?P=kq)\s*:\s*"
    r"(?P<vq>[\"'])(?P<val>[^\"\n']{1,200})(?P=vq)")


def _looks_like_opaque_credential(value: str) -> bool:
    """Their shape test, short on purpose: short technical scalars (CPU,
    local, 30) are not masked merely for sitting under a key called key."""
    if value == "***" or value.startswith(("[REDACTED", "\u00abredacted")):
        return True
    if len(value) >= 16 and re.fullmatch(r"[A-Fa-f0-9]+", value):
        return True
    if len(value) >= 20 and re.fullmatch(r"[A-Za-z0-9_./+=-]+", value):
        return True
    if len(value) < 12:
        return False
    return sum(bool(re.search(p, value))
               for p in (r"[a-z]", r"[A-Z]", r"[0-9]")) >= 2


def _should_redact_assignment(key: str, value: str) -> bool:
    """The five refusals come before it agrees, and the order is the design:
    a programmatic env lookup is code, an all-caps underscore name is a
    variable, a call is code, an already-masked value is not a secret, a
    config literal is not a secret, a path or a $VAR is configuration unless
    the key is password-class, and only then does the shape test decide."""
    if _ENV_LOOKUP_VALUE.match(value):
        return False
    if _NAME_VALUE.match(value):
        return False
    if _CALL_VALUE.match(value):
        return False
    if value == "***" or value.startswith(("[REDACTED", "\u00abredacted")):
        return False
    if value.lower() in _CONFIG_LITERALS:
        return False
    password_key = bool(_PW_KEYWORD.search(key))
    if _PATH_OR_VAR_VALUE.match(value) and not password_key:
        return False
    if password_key or _STRONG_KEYWORD.search(key) or _GLUED_ENV.match(key):
        return True
    return _looks_like_opaque_credential(value)


def _password_assign_sub(m: re.Match) -> str:
    """The shared password-assignment substitution: it asks the judgement
    instead of masking on the label alone."""
    label = m.group(1)
    val = m.group("val")
    # an UNQUOTED value has to look like one: a digit and 4+, or 10+, the
    # same discipline the prose pattern uses. Without this, "the password:
    # it changed yesterday" masks "it" (measured on main 12-17).
    quoted = label.rstrip()[-1:] in "\"'"
    if not quoted and len(val) < 10 \
            and not (len(val) >= 4 and any(c.isdigit() for c in val)):
        return m.group(0)
    # A QUOTED VALUE UNDER A CREDENTIAL KEY IS A VALUE (12-18): quoting is the
    # signal that this is a value and not the word in a sentence, so a short
    # one is masked too - "token: 'abc'" leaked while "token: abcdef" did not,
    # and the length of a password is not a reason to print it.
    if quoted and (_PW_KEYWORD.search(label) or _KEY_KEYWORD.search(label)):
        return label + "[redacted]"
    if not _should_redact_assignment(label, val.strip("\"'")):
        return m.group(0)
    return label + "[redacted]"


# The same family, not the same word (12-18): a quoted value after any of
# these keys is a value, and it is masked whatever its length - a short quoted
# password is still a password. Unquoted values keep the shape gate below.
_PASSWORD_ASSIGN_RE = re.compile(
    r"(?i)(\b(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key"
    r"|access[_-]?token|auth[_-]?token|credential)\b[\"']?\s*[:=]\s*[\"']?)"
    r"(?P<val>[^\s\"',;]{1,})")


def _redact_assignments(text: str) -> str:
    """Mask the value of a key=value pair the judgement agrees about. A bare
    colon in prose is not an assignment: the colon form needs both sides
    quoted, so a sentence containing "password:" stays readable."""
    def _eq(m: re.Match) -> str:
        key, val = m.group("key"), m.group("val")
        if not (_KEY_KEYWORD.search(key) or _PW_KEYWORD.search(key)
                or _STRONG_KEYWORD.search(key) or _GLUED_ENV.match(key)):
            return m.group(0)
        # IN A QUERY STRING THE VALUE HAS TO LOOK LIKE A CREDENTIAL (12-18):
        # ?auth=1 and ?sid=42 are flow flags, and a labelled key was enough to
        # mask them once the tail stopped being part of the value. The shape
        # test decides there; a password-class key still decides for itself.
        if m.string[m.start() - 1:m.start()] in ("?", "&") \
                and not _PW_KEYWORD.search(key):
            if not _looks_like_opaque_credential(val.strip("\"'")):
                return m.group(0)
        elif not _should_redact_assignment(key, val.strip("\"'")):
            return m.group(0)
        q = val[0] if val[:1] in "\"'" else ""
        return f"{key}={q}[redacted]{q}"

    def _colon(m: re.Match) -> str:
        key, val, q = m.group("key"), m.group("val"), m.group("vq")
        if not (_PW_KEYWORD.search(key) or _KEY_KEYWORD.search(key)
                or _STRONG_KEYWORD.search(key)):
            return m.group(0)
        if not _should_redact_assignment(key, val):
            return m.group(0)
        return f"{m.group('kq')}{key}{m.group('kq')}: {q}[redacted]{q}"

    return _ASSIGN_COLON.sub(_colon, _ASSIGN_EQ.sub(_eq, text))


_PATTERNS = [
    # Groq keys, AWS access key ids, bare JWTs (three base64url parts)
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    # URL userinfo: https://user:pass@host or https://token@host
    # (user:pass, or a long token; a plain login like git@host stays)
    re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)(?:[^/\s@\"':]+:[^/\s@\"']+"
               r"|[^/\s@\"':]{20,})(?=@)"),
    # secrets in query strings and form bodies: ?key=..., &token=...
    re.compile(r"(?i)([?&](?:api[_-]?key|apikey|key|token|access[_-]?token"
               r"|signature|secret|password|passwd|pwd|sessionid)=)"
               r"[^&\s\"'#]+"),
    # short, common names (?code=, ?sid=, ?auth=, ?sig=, ?session=,
    # ?tok=): only a value long enough to be a credential, so OAuth
    # return codes, short ids and signed-link flags still read
    re.compile(r"(?i)([?&](?:auth|sig|session|sid|code|tok)=)"
               r"[^&\s\"'#]{16,}"),
    # whole Cookie / Set-Cookie header values
    re.compile(r"(?i)(\b(?:set-)?cookie\s*:\s*)[^\r\n]+"),
    # session=..., tok=..., sessionid=... pairs (cookie style, any length)
    re.compile(r"(?i)(\b(?:sessionid|session[_-]?token"
               r"|csrf[_-]?token)\s*=\s*)[^\s;&\"']{3,}"),
    # cookie-style pairs (not query-string ones, handled above)
    re.compile(r"(?i)((?<![?&])\b(?:session|sid|tok)\s*=\s*)"
               r"[^\s;&\"']{3,}"),
    # key=value style: api_key=..., TOKEN: ..., password = "..."; a
    # password is hidden whatever its length
    _PASSWORD_ASSIGN_RE,
    re.compile(r"(?i)(\b(?:api[_-]?key|access[_-]?token|auth[_-]?token"
               r"|secret)\b[\"']?\s*[:=]\s*[\"']?)[^\s\"']{6,}"),
    # prose secrets: "the gate code is 48291", "wifi password is
    # hunter2"; the value must hold a digit so "the pin is important"
    # stays readable (dogfood 12-08 M3: gate code in summary rows).
    # J4 widened: passport/card/account numbers, locker and bare codes,
    # and a long value (10+) counts even without a digit ("correct horse"
    # style passwords); 10 keeps "the pin is important" readable
    re.compile(r"(?i)((?<![?&])\b(?:password|passcode|passphrase|pin|gate\s*code|"
               r"locker\s*code|passport(?:\s*number)?|card\s*number|"
               r"account\s*number|aadhaar|aadhar|ssn|code)\b"
               r"\s*(?:is|=|:)\s*[\"']?)"
               # A NUMBER WRITTEN IN GROUPS IS ONE VALUE (12-19): the value
               # stopped at the first space, so "card number is 4111 1111
               # 1111 1111" kept twelve digits after "[redacted]", and the
               # card pass below could not see a card in what was left. A
               # run of digit groups is taken whole before the one-token
               # forms are tried.
               r"(?:\d{2,}(?:[ \-]\d{2,})+"
               r"|(?=[^\s\"',.]*\d)[^\s\"',.]{4,}|[^\s\"',.]{10,})"),
    # a bare numeric pin: "ATM pin 9241", "pin 48291" (no 'is')
    re.compile(r"(?i)(\b(?:atm\s*pin|pin|passcode)\b\s+)(\d{4,8})\b"),
    # (no card pattern here: a card is 13-19 digits AND a Luhn checksum, so it
    # is decided by _scrub_cards below, the same rule the log boundary applies
    # to a string and to an int. A blanket "any 13-19 digit run" here redacted
    # a long id as a string and kept the same number as an int.)
    # GitHub tokens
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    # an opaque credential of any issuer: a long unbroken run of token
    # characters with a digit and an upper-case letter in it. The app's own
    # 44-byte token reached the log verbatim because every pattern above
    # expects a recognisable prefix (live 12-11). Not preceded by a URL
    # character, so a long path or URL still reads.
    re.compile(r"(?<![A-Za-z0-9/._:=-])"
               r"(?=[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-]))"
               r"(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Z])"
               r"[A-Za-z0-9_-]{32,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    # Authorization headers
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{10,}"),
    # Telegram bot token: 123456789:AAH...
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
    # common API key shapes: sk-..., nvapi-..., AIza..., xoxb-...
    re.compile(r"\b(?:sk|pk|nvapi|xox[baprs]|AIza)[A-Za-z0-9_-]{15,}\b"),
    # --- wider set (comparison row 52; shapes from Hermes redact_*) ---
    # Authorization / proxy / api-key header lines, any scheme
    re.compile(r"(?i)(\b(?:proxy-)?authorization\s*[:=]\s*[\"']?"
               r"(?:basic|bearer|token|digest|apikey|hmac)?\s*)"
               r"(?!(?:basic|bearer|token|digest|apikey|hmac)\b)"
               r"(?!\[redacted)[A-Za-z0-9._~+/=:-]{6,}"),
    re.compile(r"(?i)(\bx-(?:api|auth|access|goog-api)[a-z-]*(?:key|token)"
               r"\s*[:=]\s*[\"']?)[^\s\"',;]{6,}"),
    # connection strings: scheme://user:pass@host (any db or broker),
    # ADO/ODBC style Password=...;, and a bare password query value
    re.compile(r"(?i)((?:\b(?:server|host|data source|uid|user id)=[^;\r\n]*;"
               r"\s*)?\b(?:pwd|password|pass)=)[^;\s\"']{1,}(?=[;\s\"']|$)"),
    re.compile(r"(?i)(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|"
               r"redis|rediss|amqps?|mssql|sqlserver|oracle|clickhouse|"
               r"ftps?|sftp|smtps?|imaps?)://[^\s:/@]*:)[^\s@/]+(?=@)"),
    # JSON / quoted keys: "api_key": "...", 'client_secret': '...'
    re.compile(r"(?i)([\"'](?:[a-z0-9_.-]*(?:api[_-]?key|secret|token|"
               r"password|passwd|private[_-]?key|credential)s?)[\"']\s*:\s*"
               r"[\"'])[^\"'\r\n]{6,}"),
    # ENV_STYLE_NAMES=value in dotenv or `export` lines
    re.compile(r"(\b[A-Z][A-Z0-9_]*(?:API_?KEY|SECRET|TOKEN|PASSWORD|"
               r"PASSWD|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIALS?)\s*=\s*"
               r"[\"']?)[^\s\"']{6,}"),
    # more vendor shapes
    re.compile(r"\b(?:sk-ant-|sk-or-v1-|sk-proj-|hf_|glpat-|npm_|"
               r"shpat_|rk_live_|sk_live_|pk_live_|SG\.|ya29\.|"
               r"dop_v1_|xapp-|AKID|sq0atp-)[A-Za-z0-9._-]{12,}"),
    # a key cut short for display: sk-or-v1-ab12cd34... or ghp_ab12**** :
    # prefix + 6 or more chars + an ellipsis or masking
    re.compile(r"\b(?:sk-ant-|sk-or-v1-|sk-proj-|sk-|hf_|gh[pousr]_|"
               r"github_pat_|glpat-|nvapi-|gsk_|xox[baprs]-|AIza|AKIA|"
               r"npm_)[A-Za-z0-9_-]{6,}(?:\.{2,}|\u2026|\*{2,}|x{4,})"),
]


_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
_PEM_END = re.compile(r"-----END [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
PEM_CAP = 8192          # longest key body scrubbed after a BEGIN header


def _redact_pem(text: str) -> str:
    """Private key blocks, header through footer. A find loop with a body
    cap, so many BEGIN lines and no END stay linear. A block with no END
    (truncated output) goes from the header to the cap or end of text."""
    if "-----BEGIN" not in text:
        return text
    out, pos, n = [], 0, len(text)
    while True:
        i = text.find("-----BEGIN", pos)
        if i < 0:
            break
        m = _PEM_BEGIN.match(text, i)
        if m is None:
            out.append(text[pos:i + 10])
            pos = i + 10
            continue
        limit = min(n, m.end() + PEM_CAP)
        e = _PEM_END.search(text, m.end(), min(n, limit + 60))
        end = e.end() if e else limit
        out.append(text[pos:i])
        out.append("[redacted]")
        pos = end
    out.append(text[pos:])
    return "".join(out)


_LITERALS: set[str] = set()


def register_secret(value: str) -> None:
    """A key the app saved: scrubbed by exact value from then on, whatever
    shape it has (the patterns only know common shapes)."""
    if isinstance(value, str) and len(value) >= 8:
        _LITERALS.add(value)


def forget_secret(value: str) -> None:
    _LITERALS.discard(value)


# A model-blind secret is written as {{secret:NAME}}. It holds no value, and
# the model has to be able to write it, so the patterns below must not eat it
# ("secret:SHOP_PW" looks like a labelled secret to every one of them). Hold
# placeholders aside, scrub, put them back.
_PLACEHOLDER = re.compile(r"\{\{\s*secret:[A-Za-z0-9_.-]{1,40}\s*\}\}")


def hold_placeholders(text: str) -> tuple:
    held = []

    def keep(m):
        held.append(m.group(0))
        return "\x00ph%d\x00" % (len(held) - 1)

    return _PLACEHOLDER.sub(keep, text), held


def release_placeholders(text: str, held: list) -> str:
    for i, p in enumerate(held or []):
        text = text.replace("\x00ph%d\x00" % i, p)
    return text


def redact_literals(text: str) -> str:
    """Egress scrub for owner-facing chat (S8): exact registered secrets
    and private-key blocks only. The prose patterns stay off this path so
    a legitimate recall reply ("your gate code is 48291") still reads."""
    if not text:
        return text
    for lit in sorted(_LITERALS, key=len, reverse=True):
        if lit in text:
            text = text.replace(lit, "[redacted]")
    return _redact_pem(text)


def redact(text: str) -> str:
    if not text:
        return text
    text, _held = hold_placeholders(text)
    for lit in sorted(_LITERALS, key=len, reverse=True):
        if lit in text:
            text = text.replace(lit, "[redacted]")
    text = _redact_pem(text)
    from . import secrets
    text = secrets.scrub(text)
    def _sub(m: re.Match) -> str:
        if m.lastindex:                      # keep the label, hide the value
            return m.group(1) + "[redacted]"
        return "[redacted]"
    text = _redact_assignments(text)
    for p in _PATTERNS:
        text = p.sub(_password_assign_sub if p is _PASSWORD_ASSIGN_RE
                     else _sub, text)
    text = _scrub_credential_classes(text)
    text = _scrub_cards(text)
    return release_placeholders(text, _held)


# key-shaped credentials only: what a paste of a real key looks like.
# Deliberately narrower than _PATTERNS: no prose secrets, pins, cards or
# query strings, so a gate code or a recall answer stays verbatim (his
# words are stored as written; only credential shapes are scrubbed).
_KEY_SHAPES = [
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"\b(?:sk|pk|nvapi|xox[baprs]|AIza)[A-Za-z0-9_-]{15,}\b"),
]

# ---- credential classes (12-16): hidden on every path a value leaves by ---
# A log line, an error body and a tool result are three ways the same value
# leaves, and each was scrubbed by a different caller with a different set.
# These are the shared classes: a credential is hidden whatever carried it.
# Sources and licences are in NOTICE and docs/PROVENANCE.md.
_CRED_CLASSES = [
    # a connection string with the password in the userinfo:
    # scheme://user:pass@host. Shape from Yelp/detect-secrets
    # (detect_secrets/plugins/basic_auth.py, Apache-2.0).
    # The user may be empty: redis://:pass@host is the standard form of a
    # Redis URL and the password is the whole point of it.
    re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^/\s@\"'{}]*:)"
               r"([^/\s@\"'{}]{1,})(?=@)"),
    # a database URL whose password rides in the query string
    re.compile(r"(?i)(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?"
               r"|redis|rediss|mssql|sqlserver|oracle|clickhouse|amqps?"
               r"|jdbc:[a-z0-9]+)://[^\s\"'<>]*?[?&](?:password|passwd|pwd)=)"
               r"[^&\s\"'<>]+"),
    # AccountKey= in an Azure storage connection string (invariant,
    # analyzer/runtime/utils/secrets.py, Apache-2.0)
    re.compile(r"(?i)(\bAccountKey=)[A-Za-z0-9+/=]{8,}"),
    # an Authorization or proxy-authorization header, any scheme and any
    # value length (sentry-python scrubber.py scrubs these by header name)
    re.compile(r"(?i)(\b(?:proxy-)?authorization\s*[:=]\s*"
               r"(?:basic|bearer|digest|token|apikey|hmac)?\s*)"
               r"(?!(?:basic|bearer|token|digest|apikey|hmac)\b)"
               r"(?!\[redacted)[A-Za-z0-9._~+/=:-]{4,}"),
    # the other header names sentry's DEFAULT_DENYLIST hides
    re.compile(r"(?i)(\b(?:x-api-key|x-auth-token|x-amz-security-token"
               r"|x-goog-api-key|api-key|x-csrf-token|x-xsrf-token)\s*[:=]\s*)"
               r"(?!\[redacted)[^\s\"',;]+"),
    # a labelled value short of a full key: token=ab12cd34ef,
    # client_secret: ... (gitleaks generic-api-key shape, MIT). The value
    # has to look like a key fragment: a digit, both cases, and none of the
    # punctuation a line of code has (a label followed by an expression -
    # token = unquote(parts[2]) - is code being read, not a key; and
    # TOKEN=tok-from-env-777 is a marker, not a fragment)
    re.compile(r"(?i)(?<![.\w])(\b(?:api[_-]?key|apikey|access[_-]?key"
               r"|secret[_-]?key|client[_-]?secret|auth[_-]?token"
               r"|access[_-]?token|refresh[_-]?token|private[_-]?key"
               r"|credential|token|secret|passwd|password|pwd)\b[\"']?\s*[:=]\s*"
               r"[\"']?)(?=[A-Za-z0-9_\-+/=.~:]*\d)"
               r"(?=[A-Za-z0-9_\-+/=.~:]*(?-i:[A-Z]))"
               r"(?=[A-Za-z0-9_\-+/=.~:]*(?-i:[a-z]))"
               r"[A-Za-z0-9_\-+/=.~:]{8,}"),
    # a labelled value in one case only. The shape above wants a digit and
    # both cases, which a hex token never has - and a 32-character lowercase
    # hex string under `token=` is what an API token usually looks like
    # (token=abcdef1234567890abcdef reached the provider unchanged). Length
    # carries the confidence here instead of case variety: 16+ hex, or 24+
    # alphanumeric, under a credential label.
    re.compile(r"(?i)(?<![.\w])(\b(?:api[_-]?key|apikey|access[_-]?key"
               r"|secret[_-]?key|client[_-]?secret|auth[_-]?token"
               r"|access[_-]?token|refresh[_-]?token|private[_-]?key"
               r"|credential|token|secret)\b[\"']?\s*[:=]\s*[\"']?)"
               r"(?!\[redacted)([0-9a-fA-F]{16,}|[A-Za-z0-9]{24,})"
               r"(?![A-Za-z0-9])"),
    # a password is a credential whatever its length and shape, and the
    # judgement is the same one the prose pass uses (see _PASSWORD_ASSIGN_RE)
    _PASSWORD_ASSIGN_RE,
    # a key cut short for display, or a prefix whose tail is gone:
    # sk-or-v1-ab12cd34..., ghp_ab12cd34****, nvapi-9f8e7d6c
    re.compile(r"(?<![A-Za-z0-9_])(?:sk-ant-|sk-or-v1-|sk-proj-|sk-|hf_"
               r"|gh[pousr]_|github_pat_|glpat-|nvapi-|gsk_|xox[baprs]-"
               r"|AIza|AKIA|ASIA|npm_|SG\.|ya29\.|dop_v1_|xapp-)"
               r"[A-Za-z0-9_-]{6,}"),
]


# an unbroken run long enough to be a credential with no label and no known
# prefix. Shannon entropy over the run decides, with detect-secrets'
# Base64HighEntropyString threshold (high_entropy_strings.py, Apache-2.0).
_ENTROPY_RUN = re.compile(
    r"(?<![A-Za-z0-9_/.:=+-])([A-Za-z0-9_+-]{24,})(?![A-Za-z0-9_+=.-])")
ENTROPY_LIMIT = 4.5


def shannon_entropy(data: str) -> float:
    """Bits per character (detect-secrets high_entropy_strings.py,
    Apache-2.0, after the dkbza.org scan)."""
    if not data:
        return 0.0
    from math import log2
    counts: dict[str, int] = {}
    for ch in data:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(data)
    return -sum((c / n) * log2(c / n) for c in counts.values())


def _credential_run(run: str) -> bool:
    """A bare run that is a credential on its own: mixed case, a digit, and
    high entropy. A git SHA is 40 hex characters and stays readable, and so
    does an upper-case id such as a ULID."""
    if not any(c.islower() for c in run) or not any(c.isupper() for c in run):
        return False
    if not any(c.isdigit() for c in run):
        return False
    if re.fullmatch(r"[0-9a-fA-F]+", run):
        return False
    return shannon_entropy(run) > ENTROPY_LIMIT


def _scrub_credential_classes(text: str) -> str:
    def _sub(m: re.Match) -> str:
        if m.lastindex:                      # keep the label, hide the value
            return m.group(1) + "[redacted]"
        return "[redacted]"
    text = _redact_assignments(text)
    for p in _CRED_CLASSES:
        text = p.sub(_password_assign_sub if p is _PASSWORD_ASSIGN_RE
                     else _sub, text)

    def _run(m: re.Match) -> str:
        return "[redacted]" if _credential_run(m.group(1)) else m.group(0)
    return _ENTROPY_RUN.sub(_run, text)


def redact_credentials(text: str) -> str:
    """Hide credentials and nothing else: registered secrets, private-key
    blocks, the store's own values, the credential classes above, SSNs and
    card numbers.

    This is the set the three sinks share (a log line, an error body, a tool
    result). The prose patterns - pins, gate codes, query strings, "the
    code is 48291" - stay in redact(): a gate code is a fact about a place,
    not a credential, and hiding it makes the model blind to the one number
    a message was about."""
    if not text:
        return text
    text, _held = hold_placeholders(text)
    for lit in sorted(_LITERALS, key=len, reverse=True):
        if lit in text:
            text = text.replace(lit, "[redacted]")
    text = _redact_pem(text)
    from . import secrets
    text = secrets.scrub(text)
    text = _scrub_credential_classes(text)
    text = _SSN_RE.sub("[redacted]", text)
    text = _scrub_cards(text)
    return release_placeholders(text, _held)


SECRET_MARKER = "[secret redacted]"


def scrub_ingest(text: str) -> tuple[str, int]:
    """Inbound owner message, before anything is stored: key-shaped
    credentials are replaced with SECRET_MARKER so the chat row, the
    history API, the model lane and the memory extractor never see the
    value (S8 canary: a pasted sk-... sat in plaintext in the app db
    and /v1/history). Returns (scrubbed, count)."""
    if not text:
        return text, 0
    n = 0
    for p in _KEY_SHAPES:
        text, k = p.subn(SECRET_MARKER, text)
        n += k
    return text, n


# A payload string that is an inline data URI is bytes in a string, not text
# a model reads, and scrubbing inside one would corrupt it. Skip those by
# what they are, not by which key they sit under: `url` and `name` carry
# ordinary text too, and a credential in a URL was the case the key skip
# was hiding.
def _is_data_uri(v: str) -> bool:
    return v[:5].lower() == "data:"


# The two keys whose value the provider matches byte for byte: an assistant
# tool_calls[].id and the tool message that answers it. Rewriting either one
# makes the request invalid ("tool_call_id not found"), so they are the only
# keys left out of the scan - and the cost is real: a credential that arrived
# as an id cannot be scrubbed here without breaking the turn. Every other key
# is scanned now, `url` and `name` included, because the skip was hiding a
# credential in a URL and image payloads are skipped by shape instead.
_MATCHED_KEYS = {"id", "tool_call_id"}


def redact_egress(text: str) -> str:
    """Egress scrub for a payload on its way to a model: registered secrets,
    private-key blocks and credential shapes, and nothing else.

    This is not redact(): the prose patterns (pins, cards, query strings,
    labelled values) stay off this path, exactly as _KEY_SHAPES and
    redact_literals say they should.  A four-digit gate code the owner types
    is not a credential, and scrubbing it made the model blind to the one
    number the message was about (fragment chain: the stitched turn reached
    the provider as "the gate code is [redacted]")."""
    if not text:
        return text
    for lit in sorted(_LITERALS, key=len, reverse=True):
        if lit in text:
            text = text.replace(lit, "[redacted]")
    text = _redact_pem(text)
    from . import secrets
    text = secrets.scrub(text)
    for p in _KEY_SHAPES:
        text = p.sub("[redacted]", text)
    text = _scrub_credential_classes(text)
    text = _SSN_RE.sub("[redacted]", text)
    return _scrub_cards(text)


_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


def _luhn_ok(digits: str) -> bool:
    tot, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        tot += d
        alt = not alt
    return tot % 10 == 0


CARD_MIN, CARD_MAX = 13, 19


def is_card_number(digits: str) -> bool:
    """THE card rule, for a string and for an int alike: 13-19 digits and a
    Luhn checksum.

    One rule on both sides, deliberately (12-17). The string side used to hide
    any 13-19 digit run while the int side asked Luhn, so the same number was
    hidden as "4111111111111111" and kept as 4111111111111111 - and nobody
    reading a log later could tell why. Luhn alone redacts nothing that is not
    card-shaped, which is the right trade for a log that has to stay useful: a
    13-digit chat id, a millisecond epoch and an order number all stay
    readable, and a card number never is, whichever type it arrives as."""
    return CARD_MIN <= len(digits) <= CARD_MAX and _luhn_ok(digits)


def _scrub_cards(text: str) -> str:
    """A card number is a credential whatever path it arrives on. Luhn
    decides, so a long order number or a timestamp stays readable."""
    def sub(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return "[redacted]" if is_card_number(digits) else m.group(0)
    return _CARD_RE.sub(sub, text)


# ---- the log boundary (main 12-16): a card is a credential in a log ----
# log.jsonl is written by two modules and read by nobody but us, and it was the
# one place a card number survived: the store redacted, the inbound row read
# "save my card [redacted]", zero rows across the tables held the digits, and
# the log held {"event": "stated_not_stored", "missing": "4111,1111"} - two
# four-digit groups of the number he typed. Eight digits, so the 13-19 digit
# card pattern could not see it, and nothing else was looking.
_CARD_GROUPS = re.compile(
    r"\b[3-6]\d{3}[ ,\-]\d{6}[ ,\-]\d{5}\b"          # amex, 4-6-5
    r"|\b[3-6]\d{3}(?:[ ,\-]\d{4}){1,4}\b"           # grouped, 4s
    r"|\b(?:\d[ \-]?){12,18}\d\b")                    # ungrouped, 13-19


def _card_group(m: re.Match) -> str:
    """One match of the log's card shapes: a full number is decided by the
    same rule as everything else, a shorter run is a fragment of a card that
    was split across fields (his own line held "4111,1111"), and a fragment has
    no checksum to ask, so it is hidden."""
    digits = re.sub(r"\D", "", m.group(0))
    if len(digits) < CARD_MIN:
        return "[redacted]"
    return "[redacted]" if is_card_number(digits) else m.group(0)


def log_text(text: str) -> str:
    """One value on its way into the log: redact() first, then the card shapes
    redact() alone leaves.

    redact() is the boundary the store, the chat row and the model lane already
    use, so the log does not get a second opinion about a key or a password.
    The extra pass is only the grouped card, which is a fragment a log line
    holds ("4111,1111") rather than a number a sentence holds. A leading 3-6
    on the first group is what keeps a year pair ("2024,2025") readable, and a
    single four-digit number is untouched: a gate code is a fact about a place,
    not a credential.
    """
    if not text:
        return text
    return _CARD_GROUPS.sub(_card_group, redact(text))


def scrub_log_obj(v):
    """Every value of a log line, whatever its type. Returns (value, changed).

    The writer used to redact the string fields and pass everything else
    through, so a card inside a dict, a list or an int field was written as
    given. This walks the whole payload instead, so the boundary is the line
    rather than the one field anyone remembered. Never raises: a trace never
    breaks the thing it traces."""
    changed = 0

    def walk(x):
        nonlocal changed
        if isinstance(x, str):
            y = log_text(x)
            if y != x:
                changed += 1
            return y
        if isinstance(x, dict):
            return {k: walk(val) for k, val in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(i) for i in x]
        if isinstance(x, int) and not isinstance(x, bool) \
                and is_card_number(str(abs(x))):
            changed += 1
            return "[redacted]"
        return x
    try:
        return walk(v), changed
    except Exception:
        return v, 0


class ScrubFailed(RuntimeError):
    """The scrub could not be written, so the file still holds what it held.

    A failed scrub is not a clean file (main 12-17): this used to return 0,
    which is the same value it returns for "nothing needed scrubbing", so a
    log that still contained a card reported as clean.
    """


def scrub_log_file(path: str, limit_bytes: int = 8 * 1024 * 1024) -> int:
    """Rewrite a log file that is already on the box through the same boundary.

    A fix only changes what is written next; the line already on disk stays
    until something reaches back for it. This is that something. Every line is
    parsed and every value scrubbed, then the file is replaced atomically in
    the same directory, so a reader sees the old file or the new one and never
    half of each. Returns the number of lines changed and touches nothing when
    that is zero, so a clean log is not rewritten on every boot. A file too
    large to read in a boot is left alone and says so by returning 0."""
    try:
        if os.path.getsize(path) > limit_bytes:
            return 0
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return 0
    if not raw:
        return 0
    out, changed = [], 0
    for line in raw.splitlines():
        try:
            obj = json.loads(line)
        except Exception:
            new = log_text(line)
        else:
            obj2, n = scrub_log_obj(obj)
            new = json.dumps(obj2) if n else line
        if new != line:
            changed += 1
            out.append(new)
        else:
            out.append(line)
    if not changed:
        return 0
    tmp = path + ".scrub"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        # LOUD, AND NOT A ZERO (main 12-17): 0 is "nothing to scrub", and a
        # scrub that failed leaves exactly what it was meant to remove.
        raise ScrubFailed(
            os.path.basename(path) + ": "
            + str(getattr(e, "strerror", "") or type(e).__name__)) from e
    return changed


def scrub_logs(data_dir: str) -> int:
    """The live log and its one rotation: the rotation holds the same lines
    under another name, so a scrub that skipped it would leave a copy.

    Every file is attempted, and any failure is raised after the others have
    had their turn: one unwritable log must not stop the other from being
    scrubbed, and the caller still learns that something was not."""
    changed = 0
    failed = []
    for name in ("log.jsonl", "log.jsonl.1"):
        try:
            changed += scrub_log_file(os.path.join(data_dir, name))
        except ScrubFailed as e:
            failed.append(str(e))
    if failed:
        raise ScrubFailed("; ".join(failed))
    return changed


def cut(text: str, n: int) -> str:
    """Scrub, then cut to n characters. Never the other way round.

    A VALUE CUT IN HALF NO LONGER MATCHES (main 12-16). Every trace site used
    to do `cmd[:120]` and hand the fragment to trace(), which redacts what it
    is given - so a stored value straddling the cut was written to disk in two
    pieces, neither of which matches anything. Measured: the whole value is
    masked, the head fragment "zq7xk" and the tail fragment "2mnpq" are not.

    The length stays the caller's (fields differ); the ORDER is the one
    decision, and it is this function's. Hermes' redaction/exact_stream.py
    names the same shape for streams and holds a tail back while it could
    still be the start of a value; we have no streaming cut site, so that half
    is not ported.
    """
    return redact(str(text or ""))[:int(n)]


def scrub_messages(messages):
    """Egress scan: a copy of an OpenAI-style message list with secrets
    redacted in every text field (content, tool-call arguments), right
    before it leaves the device for a model provider. Returns
    (messages, changed) where changed counts the strings that were
    altered. Image data and structural keys are left alone. Never raises:
    on any surprise the original list is sent as is, redacted by the
    other layers."""
    changed = 0

    def walk(v, key=None):
        nonlocal changed
        if isinstance(v, str):
            if len(v) < 8 or _is_data_uri(v) or key in _MATCHED_KEYS:
                return v
            out = redact_egress(v)
            if out != v:
                changed += 1
            return out
        if isinstance(v, dict):
            if v.get("type") == "image_url":
                return v
            return {k: walk(x, k) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [walk(x, key) for x in v]
        return v

    try:
        return walk(messages), changed
    except Exception:
        return messages, 0


def scrub_obj(v):
    """Redact every string in a JSON-like value (no key is skipped: MCP
    arguments such as url or name can carry a key too). Returns
    (value, changed). Never raises: on a surprise the input is returned
    unchanged."""
    changed = 0

    def walk(x):
        nonlocal changed
        if isinstance(x, str):
            y = redact(x)
            if y != x:
                changed += 1
            return y
        if isinstance(x, dict):
            return {k: walk(val) for k, val in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(i) for i in x]
        return x
    try:
        return walk(v), changed
    except Exception:
        return v, 0
