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
    r"(?P<val>\"[^\"\n]{1,200}\"|'[^'\n]{1,200}'"
    # A HASH INSIDE A VALUE IS THE VALUE (12-19): '#' ended the value so a
    # comment after it stayed readable, and DJANGO_SECRET=k#9xq!2mz... came
    # out as "=[redacted]#9xq!2mz..." - one character hidden, the rest kept.
    # A comment starts after whitespace; a '#' glued to the value is in it.
    r"|(?:[^\s,;)&#]|(?<=[^\s=])#){1,200})")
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


def _redact_assignments(text: str, marker: str = "[redacted]",
                        label_ok=None, count=None) -> str:
    """Mask the value of a key=value pair the judgement agrees about. A bare
    colon in prose is not an assignment: the colon form needs both sides
    quoted, so a sentence containing "password:" stays readable.

    label_ok narrows which keys count (scrub_ingest passes the key-class
    test), count is a one-item list the number of masked values is added
    to, and marker is what stands in for a value."""
    def _eq(m: re.Match) -> str:
        key, val = m.group("key"), m.group("val")
        if not (_KEY_KEYWORD.search(key) or _PW_KEYWORD.search(key)
                or _STRONG_KEYWORD.search(key) or _GLUED_ENV.match(key)):
            return m.group(0)
        if label_ok is not None and (not label_ok(key) or marker in val
                                     or val.lstrip("\"'").startswith(marker[:7])):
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
        if count is not None:
            count[0] += 1
        return f"{key}={q}{marker}{q}"

    def _colon(m: re.Match) -> str:
        key, val, q = m.group("key"), m.group("val"), m.group("vq")
        if not (_PW_KEYWORD.search(key) or _KEY_KEYWORD.search(key)
                or _STRONG_KEYWORD.search(key)):
            return m.group(0)
        if label_ok is not None and (not label_ok(key) or marker in val):
            return m.group(0)
        if not _should_redact_assignment(key, val):
            return m.group(0)
        if count is not None:
            count[0] += 1
        return f"{m.group('kq')}{key}{m.group('kq')}: {q}{marker}{q}"

    return _ASSIGN_COLON.sub(_colon, _ASSIGN_EQ.sub(_eq, text))


# A CHEAP LOOK BEFORE A SCAN (12-19): each shape below is a full regex pass
# over the text, about a millisecond per 60 KB, and the egress scrub runs on
# every string of every model request - a worker's system prompt included.
# Thirty passes that each start with a literal prefix are thirty substring
# checks first; a shape whose prefix is absent cannot match, so its scan is
# skipped. (Measured: without this the worker's first model call grew enough
# for a 50 ms ack timer in tests/test_fixes.py to fire before the answer.)
_HINTS: dict = {}


def _hint(needles, pattern):
    _HINTS[pattern] = tuple(needles)
    return pattern


def _sub_shapes(text: str, shapes, repl: str = "[redacted]") -> tuple:
    """Every shape over the text, skipping a shape whose prefix is absent.
    Returns (text, count)."""
    n = 0
    for pat in shapes:
        hints = _HINTS.get(pat)
        if hints and not any(h in text for h in hints):
            continue
        text, k = pat.subn(repl, text)
        n += k
    return text, n


# THE PREFIX ENDS AT A SEPARATOR (12-19): the rule read "sk", "pk" or "AIza"
# followed by fifteen token characters, so skeleton_animation_controller,
# skill_catalog_entries and pkg_resources_entry_points were redacted from a
# stored message and failed the deliverable scan. Every issuer that uses these
# prefixes puts a '-' or '_' after them (sk-, sk_live_, pk_test_, nvapi-,
# xoxb-), and an AIza key is AIza plus 35 (30 to 40 taken, for a key that
# lost or gained a character in a paste).
_GENERIC_PREFIX = _hint(
    ("sk-", "sk_", "pk-", "pk_", "rk-", "rk_", "nvapi", "xox", "AIza"),
    re.compile(r"\b(?:(?:sk|pk|rk|nvapi|xox[abeprs])[-_][A-Za-z0-9_-]{14,}"
               r"|AIza[A-Za-z0-9_-]{30,40}(?![A-Za-z0-9_-]))"))

_NAMED_PREFIXES = _hint(
    ("sk-", "hf_", "glpat-", "npm_", "shpat_", "_live_", "SG.", "ya29.",
     "dop_v1_", "xapp-", "AKID", "sq0atp-"),
    re.compile(r"\b(?:sk-ant-|sk-or-v1-|sk-proj-|hf_|glpat-|npm_|"
               r"shpat_|rk_live_|sk_live_|pk_live_|SG\.|ya29\.|"
               r"dop_v1_|xapp-|AKID|sq0atp-)[A-Za-z0-9._-]{12,}"))

# ---- issuer shapes (rows 24 and 52, 12-19) ----
# Each of these came out of every path on main - the stored row, the summary,
# the worker report, the model egress, the tool result and the deliverable
# scan (tests/test_secret_leak_table.py has the table). The prefix carries the
# confidence, so these are also the shapes a chat reply is scrubbed of. The
# list is the reading of the gitleaks and Hermes rule sets for issuers a
# personal agent meets; the regexes are ours. A legacy Mailgun "key-" plus
# hex is left out on purpose: "cache key-<md5>" is the same shape.
_VENDOR_SHAPES = [
    _hint(("1//0",),  # Google refresh
          re.compile(r"\b1//0[A-Za-z0-9_-]{30,}")),
    _hint(("GOCSPX-",),  # Google client
          re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}")),
    _hint(("hooks.slack.com",),
          re.compile(r"\bhttps://hooks\.slack\.com/(?:services|workflows|triggers)"
                     r"/[A-Za-z0-9/_-]{20,}")),
    _hint(("discord", "Discord", "DISCORD"),
          re.compile(r"(?i)\bhttps://(?:ptb\.|canary\.)?discord(?:app)?\.com/api"
                     r"/webhooks/\d+/[A-Za-z0-9_-]{20,}")),
    # a Discord bot token: base64 of the bot's numeric id (so a digit in the
    # first part), a six-character timestamp, an HMAC
    _hint((".",),
          re.compile(r"\b[MNO](?=[A-Za-z0-9_-]{0,26}\d)[A-Za-z0-9_-]{23,27}"
                     r"\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}(?![A-Za-z0-9_-])")),
    _hint(("hvs.", "hvb.", "hvr."),  # Vault
          re.compile(r"\bhv[sbr]\.[A-Za-z0-9_-]{20,}")),
    _hint(("ATATT3",),  # Atlassian
          re.compile(r"\bATATT3[A-Za-z0-9_=-]{20,}")),
    _hint(("sbp_", "sb_secret_"),  # Supabase
          re.compile(r"\bsb(?:p|_secret)_[A-Za-z0-9_-]{32,}")),
    _hint(("shpat_", "shpss_", "shpca_", "shppa_"),  # Shopify
          re.compile(r"\bshp(?:at|ss|ca|pa)_[0-9a-fA-F]{32}\b")),
    _hint(("SK",),  # Twilio API key
          re.compile(r"\bSK[0-9a-f]{32}\b")),
    _hint(("SG.",),  # SendGrid
          re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}")),
    _hint(("AGE-SECRET-KEY-1",),
          re.compile(r"\bAGE-SECRET-KEY-1[0-9A-Z]{58}\b")),
    _hint(("PMAK-",),  # Postman
          re.compile(r"\bPMAK-[0-9a-f]{24}-[0-9a-f]{34}\b")),
    _hint(("NRAK-",),  # New Relic
          re.compile(r"\bNRAK-[A-Z0-9]{27}\b")),
    _hint(("dapi",),  # Databricks
          re.compile(r"\bdapi[0-9a-f]{32}(?:-\d)?\b")),
    _hint(("whsec_",),  # Stripe webhook
          re.compile(r"\bwhsec_[A-Za-z0-9+/=]{24,}")),
    _hint(("xapp-",),  # Slack app
          re.compile(r"\bxapp-\d-[A-Za-z0-9-]{20,}")),
    _hint(("pplx-", "xai-"),
          re.compile(r"\b(?:pplx|xai)-[A-Za-z0-9]{32,}")),
    _hint(("sntry",),  # Sentry
          re.compile(r"\bsntry[su]_[A-Za-z0-9_=+/-]{30,}")),
    # short prefixes that a snake_case name could start with: a digit in the
    # tail as well, so glc_config_default_values stays a name
    _hint(("dckr_pat_", "lin_api_", "ntn_", "figd_", "glsa_", "glc_", "r8_"),
          re.compile(r"\b(?:dckr_pat|lin_api|ntn|figd|glsa|glc|r8)_"
                     r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}")),
    _hint(("pypi-AgE",),
          re.compile(r"\bpypi-AgE[A-Za-z0-9_-]{50,}")),
    _hint(("doo_v1_", "dop_v1_", "dor_v1_"),  # DigitalOcean
          re.compile(r"\bdo[opr]_v1_[0-9a-f]{64}\b")),
    # a DSN or webhook URL whose userinfo is a bare token: the long-token
    # half of the URL rule in _PATTERNS, which redact() alone had
    _hint(("@",),
          re.compile(r"(?:(?<=http://)|(?<=https://))[A-Za-z0-9_-]{20,}(?=@)")),
]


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
    # (an opaque credential of any issuer - the app's own 44-byte token that
    # reached the log verbatim, live 12-11 - is the entropy gate's job, in
    # _scrub_credential_classes below. The ungated pattern that stood here
    # took any 32 token characters with a digit and a capital, so a long class
    # name, an IMG_2024... filename and the body of a data:image were
    # redacted too, and the deliverable scan refused those files (12-19).)
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    # Authorization headers
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{10,}"),
    # Telegram bot token: 123456789:AAH...
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
    # common API key shapes: sk-..., nvapi-..., AIza..., xoxb-...
    _GENERIC_PREFIX,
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
    _NAMED_PREFIXES,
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
# AN INLINE PICTURE IS BYTES, NOT TEXT (12-19): the body of a data:image was
# read as a run of token characters and redacted, so an HTML deliverable with
# an inline chart failed the secret scan. It is held aside with the
# placeholders. Only media types: a data:text URI can carry a key in clear,
# and it is scrubbed like any other text.
_HELD = re.compile(_PLACEHOLDER.pattern
                   + r"|\bdata:(?:image|audio|video|font)/[A-Za-z0-9.+-]+"
                     r";base64,[A-Za-z0-9+/]+={0,2}")


def hold_placeholders(text: str) -> tuple:
    held = []

    def keep(m):
        held.append(m.group(0))
        return "\x00ph%d\x00" % (len(held) - 1)

    return _HELD.sub(keep, text), held


def release_placeholders(text: str, held: list) -> str:
    for i, p in enumerate(held or []):
        text = text.replace("\x00ph%d\x00" % i, p)
    return text


def redact_literals(text: str) -> str:
    """Egress scrub for owner-facing chat (S8): exact registered secrets,
    private-key blocks, and keys that carry their issuer's prefix. The prose
    patterns stay off this path so a legitimate recall reply ("your gate
    code is 48291") still reads, and so does the entropy gate: a file link's
    token or a booking reference is something he is meant to read.

    A PREFIXED KEY IS NEVER ECHOED (rows 24 and 52, 12-19): this path knew
    only registered literals, so an sk-proj- or ghp_ key that reached a reply
    by any route the other scrubs missed - a worker's own words, a model that
    reconstructed one, a value no scrub had seen - went to his chat as
    written. The prefix is the confidence: sk-, ghp_, xoxb-, AIza and the
    rest of _KEY_SHAPES are not words."""
    if not text:
        return text
    for lit in sorted(_LITERALS, key=len, reverse=True):
        if lit in text:
            text = text.replace(lit, "[redacted]")
    text = _redact_pem(text)
    text, held = hold_placeholders(text)
    text = _sub_shapes(text, _CHAT_SHAPES)[0]
    return release_placeholders(text, held)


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
    _hint(("gsk_",), re.compile(r"\bgsk_[A-Za-z0-9]{20,}")),
    _hint(("AKIA", "ASIA"), re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    _hint(("eyJ",), re.compile(
        r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    _hint(("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
          re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    _hint(("github_pat_",), re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    _hint((":",), re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")),
    _GENERIC_PREFIX,
] + _VENDOR_SHAPES

# what a chat reply is scrubbed of besides literals (see redact_literals)
_CHAT_SHAPES = _KEY_SHAPES + [_NAMED_PREFIXES]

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
# prefix. Shannon entropy over the run decides, after detect-secrets'
# Base64HighEntropyString (high_entropy_strings.py, Apache-2.0); since 12-19
# the threshold scales with the run's length and a word test sits beside it
# (looks_random below).
# A FULL STOP ENDS A SENTENCE, NOT A RUN (12-19): the run refused to match
# when a '.' followed it, which kept a filename readable and also kept a key
# that ended a sentence. A dot followed by a token character is a filename;
# a dot followed by a space or the end is punctuation.
_ENTROPY_RUN = re.compile(
    r"(?<![A-Za-z0-9_/.:=+-])([A-Za-z0-9_+-]{24,})"
    r"(?![A-Za-z0-9_+=/-])(?!\.[A-Za-z0-9])")
# the same with the standard base64 alphabet: an AWS secret access key is 40
# characters with '/' and '+' in it and matched none of the runs above. It
# must hold a '/' or a '+' (otherwise the run above has it) and may not start
# or end with '/', so a path is never read as one; a path is also wordy, which
# the gate below refuses.
_B64_RUN = re.compile(
    r"(?<![A-Za-z0-9_/.:=+-])([A-Za-z0-9+][A-Za-z0-9+/]{22,}[A-Za-z0-9+]={0,2})"
    r"(?![A-Za-z0-9_+/=-])(?!\.[A-Za-z0-9])")
RUN_MAX = 256           # longer than any key: a payload, not a credential
# an IPFS v0 content id is 46 base58 characters starting Qm: random by
# construction and public by purpose
_CID = re.compile(r"Qm[1-9A-HJ-NP-Za-km-z]{44}")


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


_SEGMENTS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+|[^A-Za-z0-9]")


def _structure(run: str) -> float:
    """The share of a run that reads as words, dates or separators: camel and
    snake segments of four letters or more, digit groups of four or more, and
    the punctuation between them. A class name or a camera filename is mostly
    that (0.8 and up); a random token almost never is - measured on 5,000
    random tokens per alphabet and length, the 99.9th percentile was 0.75 at
    24 characters and lower above it."""
    good = 0
    for seg in _SEGMENTS.findall(run):
        if len(seg) >= 4 or not seg.isalnum():
            good += len(seg)
    return good / len(run)


def looks_random(run: str) -> bool:
    """THE UNLABELLED GATE (rows 24 and 52, 12-19): is this run a credential
    on its own, with no label and no issuer prefix to say so?

    The old test was "mixed case, a digit, entropy over 4.5 bits", and 4.5 is
    a ceiling a 24-character run can barely reach (log2(24) is 4.58), so a
    random 24 to 30 character key was almost never caught while a long class
    name was. Three questions instead, each measured on random tokens of the
    alphabets keys use and on the identifiers, filenames and hashes a log
    holds (tests/test_secret_leak_table.py): does it hold the character
    classes a key holds, is its entropy near what a random string of its
    length would have, and is it NOT made of words and dates. A hex run is a
    hash or a SHA and stays readable, and so does an upper-case id shorter
    than 32 (a ULID)."""
    n = len(run)
    if n < 24 or n > RUN_MAX:
        return False
    lower = any(c.islower() for c in run)
    upper = any(c.isupper() for c in run)
    if not any(c.isdigit() for c in run) or not upper:
        return False
    if not lower and n < 32:
        return False
    if re.fullmatch(r"[0-9a-fA-F]+", run) or _CID.fullmatch(run):
        return False
    from math import log2
    ceiling = log2(min(n, 64 if lower else 36))
    if shannon_entropy(run) < 0.8 * ceiling:
        return False
    return _structure(run) < 0.75


def _scrub_credential_classes(text: str) -> str:
    def _sub(m: re.Match) -> str:
        if m.lastindex:                      # keep the label, hide the value
            return m.group(1) + "[redacted]"
        return "[redacted]"
    # the issuer shapes and the key shapes, on every path, and first (12-19):
    # a JWT and a Telegram bot token were hidden from the model by _KEY_SHAPES
    # and kept in a tool result and an error body, which read only the list
    # below; and the short prefix rule there took "SG." plus the first part
    # of a SendGrid key and left the second part for the reader
    text = _sub_shapes(text, _KEY_SHAPES)[0]
    text = _redact_assignments(text)
    for p in _CRED_CLASSES:
        text = p.sub(_password_assign_sub if p is _PASSWORD_ASSIGN_RE
                     else _sub, text)

    def _run(m: re.Match) -> str:
        return "[redacted]" if looks_random(m.group(1)) else m.group(0)
    text = _ENTROPY_RUN.sub(_run, text)
    return _B64_RUN.sub(
        lambda m: _run(m) if ("/" in m.group(1) or "+" in m.group(1))
        else m.group(0), text)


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
    and /v1/history). Returns (scrubbed, count).

    THE NOTICE SEES WHAT THE ROW HIDES (12-19): this read _KEY_SHAPES alone,
    while the stored-row redaction (store.add_message -> redact) also knew
    the named issuer prefixes and labelled values. So an hf_, glpat- or npm_
    token, or an OPENAI_API_KEY=... line with no known prefix, was hidden in
    the row with no word to him and went to the model in the turn it arrived
    in. The count here is what the "that looked like an API key" notice
    reads, so it now reads the same issuer shapes the chat scrub does
    (_CHAT_SHAPES) and the labelled values the row redaction masks, through
    the same assignment judgement - for keys only. A password-class label
    (password=, pwd:) is left to the row redaction as before: the notice
    says "API key", and a password he types to have something done is not
    one."""
    if not text:
        return text, 0
    text, held = hold_placeholders(text)
    text, n = _sub_shapes(text, _CHAT_SHAPES, SECRET_MARKER)
    count = [n]
    text = _redact_assignments(text, SECRET_MARKER, _ingest_key_label, count)

    def _labelled(m: re.Match) -> str:
        label, val = m.group(1), m.group("val")
        if not _ingest_key_label(label) or SECRET_MARKER[:7] in val:
            return m.group(0)
        if _password_assign_sub(m) == m.group(0):
            return m.group(0)
        count[0] += 1
        return label + SECRET_MARKER
    text = _PASSWORD_ASSIGN_RE.sub(_labelled, text)
    return release_placeholders(text, held), count[0]


def _ingest_key_label(label: str) -> bool:
    """A key-class label (key, token, secret, credential, auth, bearer,
    session) that is not a password-class one."""
    label = label.strip().rstrip(":=\"' ")
    if _PW_KEYWORD.search(label) or re.search(r"(?i)pass(?:word|wd|phrase)?\b"
                                              r"|pwd", label):
        return False
    return bool(_KEY_KEYWORD.search(label)
                or re.search(r"(?i)\b(?:api[_-]?key|access[_-]?token"
                             r"|auth[_-]?token|secret|token|credential)\b",
                             label))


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
    # THE PLACEHOLDER REACHES THE MODEL WHOLE (row 37, 12-19): this path ran
    # _scrub_credential_classes without holding placeholders, while redact()
    # and redact_credentials() both held them first. The labelled-secret
    # pattern keeps its label, so the one string the model is told to write
    # - {{secret:NAME}} - arrived as "{{secret:[redacted]", name and closing
    # braces gone, on the very turn the tool result says to write it. Held
    # aside here for the same reason: it carries no value, and a model that
    # cannot write it cannot use a saved secret.
    text, held = hold_placeholders(text)
    for lit in sorted(_LITERALS, key=len, reverse=True):
        if lit in text:
            text = text.replace(lit, "[redacted]")
    text = _redact_pem(text)
    from . import secrets
    text = secrets.scrub(text)
    # (the key shapes run inside _scrub_credential_classes since 12-19; a
    # second pass here was the same thirty scans twice on every request)
    text = _scrub_credential_classes(text)
    text = _SSN_RE.sub("[redacted]", text)
    text = _scrub_cards(text)
    return release_placeholders(text, held)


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


_STAMP = re.compile(r"(20\d\d)(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)")


def _is_stamp(text: str) -> bool:
    """A file-name time stamp, YYYYMMDD-HHMMSS, with a real date and time.

    A BACKUP'S NAME WAS HIDDEN AS A CARD (12-23). Fourteen digits with a dash
    is card-shaped, so a stamp like 20261223-093638 was redacted whenever its
    digits happened to pass Luhn - about one in ten - and the restore list
    showed "pre-migration-tasks.ack_sent-[redacted].db", a name he cannot
    pick. Main's CI caught it twice (test_backups_lists_what_he_can_go_back_to).
    No card is written 8-6 with a dash; a 14-digit card is grouped 4-6-4."""
    m = _STAMP.fullmatch(text.strip())
    if not m:
        return False
    y, mo, d, h, mi, se = (int(x) for x in m.groups())
    return 1 <= mo <= 12 and 1 <= d <= 31 and h <= 23 and mi <= 59 and se <= 59


def _scrub_cards(text: str) -> str:
    """A card number is a credential whatever path it arrives on. Luhn
    decides, so a long order number or a timestamp stays readable."""
    def sub(m: re.Match) -> str:
        if _is_stamp(m.group(0)):
            return m.group(0)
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
    if _is_stamp(m.group(0)):
        return m.group(0)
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
