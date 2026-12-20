"""Out-of-band consent: one-time approval and secret-entry links.

Ported from the SOP approval plane of zeroclaw (zeroclaw-labs/zeroclaw,
Apache-2.0), read at module level and rewritten for Solus's SQLite and
asyncio world; no source vendored. The four parts taken from it:

  * ONE gate-clearing entry point. A decision reaches a gate through
    `resolve` and nowhere else, whatever channel carried it (a Telegram
    button, a command, the app, a link page).
  * A PRINCIPAL DERIVED FROM THE TRANSPORT, never from the request body,
    recorded with every decision. The agent that asked is one principal,
    and it cannot clear its own gate: a risky action is never approved by
    the thing that wants to run it.
  * AN APPEND-ONLY LEDGER: requested, approved, denied, timed_out, used,
    refused. What the owner decided, who they were, and when.
  * A FAIL-CLOSED TIMEOUT. An unanswered gate expires and the action does
    not run; there is no path where silence becomes a yes.

On top of that sits the piece Solus was missing for the owner's 8 Dec
direction ("secret storage and vault-style links"): a gate whose answer is
a VALUE rather than a yes. The model can only ask for a secret by name;
the owner types it on a one-time page; the value goes straight into
solus/secrets.py and never touches a prompt, a tool result, a log or an
error body.

data/consent.db (mode 0600) holds gates and the ledger. Only the sha256 of
a link token is stored, so a copy of the database cannot be turned back
into working links. Values are never stored here at all: a secret gate
keeps the NAME and the hosts, nothing else.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import secrets as _rand

from . import secrets as _vault

SOURCES = ("agent", "telegram_button", "telegram_command", "app", "link",
           "system")
KINDS = ("approve", "secret", "factor_enrol", "reveal")

OPEN = "open"
APPROVED = "approved"
DENIED = "denied"
EXPIRED = "expired"
USED = "used"

DEFAULT_TTL = 900          # 15 minutes: long enough to answer, short
MAX_TTL = 86400            # enough that a forgotten link stops working
MAX_SUMMARY = 700

_NAME_OK = re.compile(r"[A-Za-z0-9_.-]{1,40}")

# THE RULE IN WORDS, SAID ONCE (row 33, 12-19): the model used to learn this
# only from a refusal, after naming the item the way the owner would ("HDFC
# netbanking") and spending a step recovering - and a model that invents a
# spelling under a refusal may write a different name later than the one it
# asked for. The same sentence is request_secret's and generate_password's
# schema description (tools.py) and both refusals here, so the schema cannot
# promise something the validator refuses.
NAME_RULE = ("1-40 chars of letters, digits, dot, dash or underscore, "
             "no spaces")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gates (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    card TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    risk TEXT NOT NULL DEFAULT 'high',
    secret_name TEXT NOT NULL DEFAULT '',
    hosts TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL,
    choice TEXT NOT NULL DEFAULT '',
    principal TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    decided_at REAL,
    -- ROW 56: this gate is not cleared by a tap. The page asks for a code
    -- from his authenticator before it counts as an answer.
    needs_factor INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ledger (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    gate_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    principal TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS gates_state ON gates(state, expires_at);
CREATE INDEX IF NOT EXISTS ledger_gate ON ledger(gate_id);
"""

_path = ""
_base = ""
_ttl = DEFAULT_TTL
_ready = False

# THE CODE CHECK BELONGS WHERE THE GATE IS CLEARED (12-17). It used to live
# in the HTTP handler that rendered the page, so clearing the gate was only
# as safe as every caller remembering to ask first. The process that owns
# the store installs the verifier; a process with none cannot clear a gated
# gate at all, which is the fail-closed direction.
_factor_verifier = None


class ConsentError(ValueError):
    """A refused consent operation, with a plain reason safe to show."""


class Principal:
    """Who answered, and through which transport.

    Built only by the code that terminates that transport: a Telegram
    button handler constructs `telegram_button`, the link page constructs
    `link`, the timeout tick constructs `system`. Nothing reads a principal
    out of a request body, so a caller cannot claim to be the owner."""

    __slots__ = ("source", "identity", "channel")

    def __init__(self, source: str, identity: str = "", channel: str = ""):
        if source not in SOURCES:
            raise ConsentError(f"unknown principal source {source!r}")
        self.source = source
        self.identity = str(identity or "")[:120]
        self.channel = str(channel or "")[:60]

    # -- the transports Solus actually has -------------------------------
    @classmethod
    def agent(cls, name: str = "") -> "Principal":
        return cls("agent", name, name or "agent")

    @classmethod
    def telegram_button(cls, user: str = "") -> "Principal":
        return cls("telegram_button", user, "telegram")

    @classmethod
    def telegram_command(cls, user: str = "") -> "Principal":
        return cls("telegram_command", user, "telegram")

    @classmethod
    def app(cls, client: str = "") -> "Principal":
        return cls("app", client, "app")

    @classmethod
    def link(cls) -> "Principal":
        # the token IS the credential: the page holds no user identity and
        # must not pretend to one
        return cls("link", "", "link")

    @classmethod
    def system(cls) -> "Principal":
        return cls("system", "", "system")

    def label(self) -> str:
        return self.identity or self.source

    def is_out_of_band(self) -> bool:
        """True when the answer came from something other than the agent
        that asked. Only these principals can clear a gate."""
        return self.source != "agent"

    def as_dict(self) -> dict:
        return {"source": self.source, "identity": self.identity,
                "channel": self.channel}

    def __repr__(self) -> str:                    # pragma: no cover - debug
        return f"Principal({self.source}:{self.label()})"


def configure(data_dir: str, base_url: str = "", ttl: int = DEFAULT_TTL
              ) -> None:
    """Point the store at a data dir. base_url is the public origin a link
    is built on ("" means no link is offered, only in-chat answers)."""
    global _path, _base, _ttl, _ready
    _path = os.path.join(data_dir, "consent.db")
    _base = str(base_url or "").rstrip("/")
    try:
        _ttl = max(60, min(MAX_TTL, int(ttl or DEFAULT_TTL)))
    except (TypeError, ValueError):
        _ttl = DEFAULT_TTL
    _ready = False


def set_factor_verifier(fn) -> None:
    """Install the second-factor check this process can perform.

    Called by whoever holds the store (the app API that serves the page).
    None means the check cannot be run here, and `resolve` refuses to clear a
    gated gate rather than approving it without one."""
    global _factor_verifier
    _factor_verifier = fn


def _check_factor(code) -> tuple[bool, str]:
    fn = _factor_verifier
    if fn is None:
        return False, ("the second factor cannot be checked here, so this "
                       "was not approved")
    try:
        return fn(code)
    except Exception as e:                 # noqa: BLE001 - refuse, never pass
        return False, (f"the code could not be checked "
                       f"({type(e).__name__})")


def configured() -> bool:
    return bool(_path)


def base_url() -> str:
    return _base


# ---- storage ----------------------------------------------------------

def _connect() -> sqlite3.Connection:
    global _ready
    if not _path:
        raise ConsentError("consent is not configured")
    fresh = not os.path.exists(_path)
    conn = sqlite3.connect(_path, timeout=10)
    conn.row_factory = sqlite3.Row
    if fresh:
        try:
            os.chmod(_path, 0o600)
        except OSError:
            pass
    # THE MODE IS A SWITCH, AND IT APPLIES HERE TOO (main 12-19): the consent
    # store is a second database on the same filesystem, so leaving it on WAL
    # while the main store moved to a rollback journal would keep the mapped
    # wal-index - and the SIGBUS class - alive in the one file nobody would
    # think to look at.
    from .store import wanted_journal_mode
    conn.execute("PRAGMA journal_mode=" + wanted_journal_mode(
        os.path.dirname(_path) or None))
    conn.execute("PRAGMA synchronous=FULL")
    if not _ready:
        conn.executescript(_SCHEMA)
        # a database written before the column existed keeps its rows and
        # gains the column, rather than failing to open (row 56)
        try:
            conn.execute("ALTER TABLE gates ADD COLUMN needs_factor "
                         "INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        _ready = True
    return conn


@contextlib.contextmanager
def _db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _hash(token: str) -> str:
    return hashlib.sha256(str(token or "").encode()).hexdigest()


def _clean(text) -> str:
    """Text that goes into the database: never a stored secret value."""
    t = " ".join(str(text or "").split())
    try:
        from .redact import redact
        t = redact(t)
    except Exception:                      # noqa: BLE001 - never lose a gate
        pass
    try:
        t = _vault.scrub(t)
    except Exception:                      # noqa: BLE001
        pass
    return t


def _clean_lines(text) -> str:
    """The same cleaning as _clean, with the line breaks kept.

    A gate's summary is a card: the ask, then the words on their own lines,
    then the notes after them. Collapsing it to one line threw that structure
    away before the page ever saw it (#82), so the summary keeps its lines -
    spaces still collapse inside a line, and runs of blank lines become one -
    and it is redacted and scrubbed exactly as a one-line summary is.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    kept: list = []
    for line in raw.split("\n"):
        line = " ".join(line.split())
        if line or (kept and kept[-1]):
            kept.append(line)
    t = "\n".join(kept).strip("\n")
    try:
        from .redact import redact
        t = redact(t)
    except Exception:                      # noqa: BLE001 - never lose a gate
        pass
    try:
        t = _vault.scrub(t)
    except Exception:                      # noqa: BLE001
        pass
    return t


def action_digest(*parts) -> str:
    """A stable digest of exactly what is being approved. An approval for
    one action can never clear another."""
    raw = json.dumps([str(p) for p in parts], ensure_ascii=False,
                     sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _ledger(gate_id: str, kind: str, principal: Principal,
            decision: str = "", reason: str = "", ts: float | None = None
            ) -> None:
    try:
        with _db() as conn:
            conn.execute(
                "INSERT INTO ledger (gate_id, kind, principal, decision, "
                "reason, ts) VALUES (?,?,?,?,?,?)",
                (str(gate_id), str(kind),
                 json.dumps(principal.as_dict()) if principal else "",
                 str(decision or ""), _clean(reason)[:300],
                 float(ts if ts is not None else time.time())))
    except sqlite3.Error:                  # noqa: BLE001 - the gate matters
        pass                               # more than its history row


def _pub(row) -> dict | None:
    """A gate as callers see it: never the token, never a token hash."""
    if row is None:
        return None
    d = dict(row)
    d.pop("token_hash", None)
    try:
        d["hosts"] = json.loads(d.get("hosts") or "[]")
    except ValueError:
        d["hosts"] = []
    try:
        d["principal"] = json.loads(d.get("principal") or "{}")
    except ValueError:
        d["principal"] = {}
    return d


# ---- gates ------------------------------------------------------------

def link(token: str, kind: str = "approve") -> str:
    """The one-time link for this token, or "" when no public origin is
    configured (the card then carries only in-chat answers)."""
    base = _base
    if not base or not token:
        return ""
    return f"{base}{page_path(kind)}{token}"


def page_path(kind: str = "approve") -> str:
    return {  "approve": "/c/", "secret": "/s/", "factor_enrol": "/f/",
              "reveal": "/r/"}[kind]


def open_gate(kind: str, summary: str, *, digest: str = "", card: str = "",
              risk: str = "high", secret_name: str = "",
              hosts: list | None = None, ttl: int | None = None,
              needs_factor: bool = False) -> dict:
    """Open a gate and return it WITH its token. The token is returned once
    and only its hash is stored; `link()` turns it into a URL."""
    if kind not in KINDS:
        raise ConsentError("kind is one of " + ", ".join(KINDS))
    try:
        sweep()                 # tidy the ones nobody answered, cheaply
    except sqlite3.Error:       # noqa: BLE001 - never block a new request
        pass
    token = _rand.token_urlsafe(32)
    gate_id = "cg-" + _rand.token_hex(8)
    now = time.time()
    life = max(60, min(MAX_TTL, int(ttl or _ttl or DEFAULT_TTL)))
    name = str(secret_name or "").strip()
    if kind in ("secret", "reveal"):
        if not _NAME_OK.fullmatch(name):
            raise ConsentError(f"secret names are {NAME_RULE}")
        if kind == "secret" and not [h for h in (hosts or [])
                                     if str(h).strip()]:
            raise ConsentError("list at least one host the secret is for")
    hlist = [str(h).strip().lower().lstrip("*.") for h in (hosts or [])
             if str(h).strip()]
    # THE SUMMARY KEEPS ITS LINES (#82): it is the card, laid out, and the
    # page that shows it reads the structure rather than inventing one.
    summary_text = _clean_lines(summary)[:MAX_SUMMARY]
    with _db() as conn:
        conn.execute(
            "INSERT INTO gates (id, token_hash, kind, card, digest, summary,"
            " risk, secret_name, hosts, state, created_at, expires_at,"
            " needs_factor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (gate_id, _hash(token), kind, str(card or ""), str(digest or ""),
             summary_text, str(risk or "high"), name,
             json.dumps(hlist), OPEN, now, now + life,
             1 if needs_factor else 0))
    _ledger(gate_id, "requested", Principal.system())
    return {"id": gate_id, "token": token, "kind": kind,
            "needs_factor": 1 if needs_factor else 0,
            "summary": summary_text, "card": str(card or ""),
            "digest": str(digest or ""), "secret_name": name, "hosts": hlist,
            "created_at": now, "expires_at": now + life,
            "link": link(token, kind)}


def _by_id(gate_id: str):
    if not gate_id:
        return None
    with _db() as conn:
        return conn.execute("SELECT * FROM gates WHERE id=?",
                            (str(gate_id),)).fetchone()


def _by_token(token: str):
    if not token or not isinstance(token, str) or len(token) > 200:
        return None
    with _db() as conn:
        return conn.execute("SELECT * FROM gates WHERE token_hash=?",
                            (_hash(token),)).fetchone()


def state(gate_id: str) -> str:
    row = _by_id(gate_id)
    return str(row["state"]) if row else ""


def get(gate_id: str) -> dict | None:
    return _pub(_by_id(gate_id))


def cleared_by_link(gate_id: str) -> bool:
    """True when the gate was cleared by its page (a link principal).

    The durable answer to "did the page clear this card". The card's own
    answer path asks this instead of trusting a `via` argument or an
    in-memory flag, which is what makes a page answer work across processes
    and a claimed one impossible (12-17)."""
    row = _by_id(gate_id)
    if row is None or str(row["state"]) != APPROVED:
        return False
    try:
        p = json.loads(row["principal"] or "{}")
    except (TypeError, ValueError):
        return False
    return str((p or {}).get("source") or "") == "link"


def by_token(token: str) -> dict | None:
    """The gate a link token names, for the page that renders it."""
    row = _by_token(token)
    if row is None:
        return None
    if row["state"] == OPEN and float(row["expires_at"]) <= time.time():
        _expire(row)
        row = _by_id(str(row["id"]))
    return _pub(row)


def _expire(row, now: float | None = None) -> bool:
    """Fail closed: an unanswered gate becomes expired, never approved."""
    with _db() as conn:
        cur = conn.execute(
            "UPDATE gates SET state=?, decided_at=? WHERE id=? AND state=?",
            (EXPIRED, float(now if now is not None else time.time()),
             str(row["id"]), OPEN))
        done = cur.rowcount == 1
    if done:
        _ledger(str(row["id"]), "timed_out", Principal.system())
    return done


def sweep(now: float | None = None) -> int:
    """Expire every gate whose time ran out. The timeout tick calls this;
    a gate nobody answered is a gate nobody approved."""
    now = float(now if now is not None else time.time())
    try:
        with _db() as conn:
            rows = conn.execute(
                "SELECT * FROM gates WHERE state=? AND expires_at<=?",
                (OPEN, now)).fetchall()
    except sqlite3.Error:                  # noqa: BLE001
        return 0
    return sum(1 for r in rows if _expire(r, now))


def resolve(token: str, decision, principal: Principal, *,
            reason: str = "", choice: str = "once", code: str = "") -> dict:
    """THE one gate-clearing entry point.

    Returns {"outcome", "gate"}: approved | denied | already_answered |
    expired | unknown | wrong_kind | self_approval_refused | needs_factor |
    code_refused.

    A gate marked needs_factor is cleared by the page and nothing else, and
    only with a code this process verified. Both rules are enforced HERE,
    not in the handler that happens to call it: the check is part of
    clearing the gate, so a second caller cannot skip it (12-17)."""
    if not isinstance(principal, Principal):
        raise ConsentError("a principal is required")
    row = _by_token(token)
    if row is None:
        return {"outcome": "unknown", "gate": None}
    if principal.source == "agent":
        # the thing that wants to act cannot approve itself
        _ledger(str(row["id"]), "refused", principal, "self_approval")
        return {"outcome": "self_approval_refused", "gate": _pub(row)}
    if row["kind"] == "factor_enrol":
        # THE ENROLMENT PAGE IS SPENT, NOT DECIDED. There is nothing to
        # approve: the seed has been shown once and the page must not be
        # reachable again with the same token. Same one-use rule, no code.
        now = time.time()
        with _db() as conn:
            cur = conn.execute(
                "UPDATE gates SET state=?, choice='once', principal=?, "
                "decided_at=? WHERE id=? AND state=? AND expires_at>?",
                (APPROVED, json.dumps(principal.as_dict()), now,
                 str(row["id"]), OPEN, now))
            changed = cur.rowcount == 1
        if changed:
            _ledger(str(row["id"]), "seen", principal, "enrolment")
            return {"outcome": APPROVED, "gate": get(str(row["id"]))}
        return {"outcome": "already_answered", "gate": _pub(_by_id(str(row["id"])))}
    if row["kind"] != "approve":
        return {"outcome": "wrong_kind", "gate": _pub(row)}
    now = time.time()
    yes = decision is True or str(decision).lower() in ("approve", "yes",
                                                        "true", "1")
    if yes and int(row["needs_factor"] or 0):
        # THE PAGE IS THE ONLY SURFACE THAT CAN ANSWER THIS (row 56): the
        # conversation that asked for the command can also press a button in
        # it, and the code comes from a device that conversation cannot
        # reach. A non-link principal is refused, not checked.
        if principal.source != "link":
            _ledger(str(row["id"]), "refused", principal, "needs_factor")
            return {"outcome": "needs_factor", "gate": _pub(row),
                    "why": ("this one cannot be undone, and only its page, "
                            "with a code from the authenticator, can clear "
                            "it")}
        ok, why = _check_factor(code)
        if not ok:
            # a wrong code does not spend the gate: a typo must not cost him
            # the action
            _ledger(str(row["id"]), "refused", principal, "wrong_code", why)
            return {"outcome": "code_refused", "gate": _pub(row), "why": why}
    want = APPROVED if yes else DENIED
    if choice not in ("once", "session", "always"):
        choice = "once" if yes else "deny"
    vault = is_vault_use(row)
    if vault and choice == "session":
        choice = "once"          # a vault tap offers once or always, no more
    with _db() as conn:
        cur = conn.execute(
            "UPDATE gates SET state=?, choice=?, principal=?, reason=?, "
            "decided_at=? WHERE id=? AND state=? AND expires_at>?",
            (want, choice if yes else "deny",
             json.dumps(principal.as_dict()), _clean(reason)[:300], now,
             str(row["id"]), OPEN, now))
        changed = cur.rowcount == 1
    if changed and vault:
        return _resolve_vault_use(row, yes, choice, principal, reason, now)
    if changed:
        _ledger(str(row["id"]), want, principal,
                "approve" if yes else "deny", reason)
        return {"outcome": want, "gate": get(str(row["id"]))}
    cur = _by_id(str(row["id"]))
    st = str(cur["state"]) if cur is not None else ""
    if cur is not None and st == OPEN:
        _expire(cur, now)
        st = EXPIRED
    return {"outcome": "expired" if st == EXPIRED else "already_answered",
            "gate": _pub(cur)}


# ---- a saved item used on a site it is not saved for (issue 100, piece 1)
# vaultgate opens an ordinary approve gate naming the item (secret_name) and
# the target origin (hosts[0]); no other approve gate carries a secret_name,
# so that is how one is told apart, with no schema change. The tap offers
# Allow once, Always allow and Deny, and every answer is a ledger row that
# says which item, which origin, which choice, and when (the row's ts).

def is_vault_use(gate) -> bool:
    """True for a gate vaultgate opened: kind approve with an item name."""
    if gate is None:
        return False
    try:
        return str(gate["kind"]) == "approve" and bool(
            str(gate["secret_name"] or ""))
    except (KeyError, IndexError, TypeError):
        return False


def vault_origin(gate) -> str:
    try:
        hosts = gate["hosts"]
    except (KeyError, IndexError, TypeError):
        return ""
    if isinstance(hosts, str):
        try:
            hosts = json.loads(hosts or "[]")
        except ValueError:
            hosts = []
    return str((hosts or [""])[0] or "")


def vault_reason(name: str, origin: str, choice: str) -> str:
    """The ledger line for one vault answer or use. item=, not secret=: the
    redactor treats secret=<word> as an assignment and masks the name."""
    return f"item={name} origin={origin} choice={choice}"


def _resolve_vault_use(row, yes: bool, choice: str, principal: Principal,
                       reason: str, now: float) -> dict:
    gate_id = str(row["id"])
    name = str(row["secret_name"])
    origin = vault_origin(row)
    line = vault_reason(name, origin, choice if yes else "deny")
    if reason:
        line += " note=" + str(reason)
    _ledger(gate_id, APPROVED if yes else DENIED, principal,
            "approve" if yes else "deny", line)
    if not yes:
        return {"outcome": DENIED, "gate": get(gate_id)}
    if choice == "always":
        # THE PERMISSION EXISTS THE MOMENT HE TAPS, not at the next fill: the
        # origin goes onto the item as a stored, revocable grant and the gate
        # is spent, so there is no approved gate left lying around for it.
        ok = False
        try:
            ok = _vault.grant_origin(name, origin, gate_id)
        except Exception:                  # noqa: BLE001 - say it, never pass
            ok = False
        with _db() as conn:
            conn.execute("UPDATE gates SET state=? WHERE id=? AND state=?",
                         (USED, gate_id, APPROVED))
        if ok:
            _ledger(gate_id, "granted", principal, "always",
                    vault_reason(name, origin, "always"))
        else:
            _ledger(gate_id, "refused", principal, "grant_failed",
                    vault_reason(name, origin, "always"))
        return {"outcome": APPROVED, "gate": get(gate_id), "granted": ok}
    # ALLOW ONCE: the fill has to run after he taps, so the approval gets a
    # fresh window of the configured TTL from the tap rather than whatever was
    # left of the link's. It is still one use (consume) and still fails
    # closed when that window runs out.
    with _db() as conn:
        conn.execute("UPDATE gates SET expires_at=? WHERE id=? AND state=?",
                     (now + (_ttl or DEFAULT_TTL), gate_id, APPROVED))
    return {"outcome": APPROVED, "gate": get(gate_id)}


def gates_for(digest: str, kind: str = "approve") -> list:
    """Every gate of this kind opened for exactly this action, newest first.
    Gates whose time ran out are expired first, so an OPEN one here is live."""
    if not digest:
        return []
    try:
        sweep()
    except sqlite3.Error:                  # noqa: BLE001
        pass
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM gates WHERE digest=? AND kind=? "
            "ORDER BY created_at DESC LIMIT 50",
            (str(digest), str(kind))).fetchall()
    return [_pub(r) for r in rows]


def note(gate_id: str, kind: str, decision: str = "", reason: str = ""
         ) -> None:
    """Add a ledger row against a gate, from this process (system). For
    records that are not an answer: a use under a stored grant, a revoke."""
    _ledger(str(gate_id or ""), str(kind), Principal.system(), decision,
            reason)


def expire(gate_id: str) -> bool:
    """Close an open gate now, fail closed (used when its link never went
    out, so the request is not left holding the pair)."""
    row = _by_id(gate_id)
    if row is None:
        return False
    return _expire(row)


def record_channel_decision(card_id: str, granted: bool, choice: str = "",
                            principal: Principal | None = None,
                            reason: str = "") -> str:
    """Note a decision the owner already made through a channel that has
    its own answer path (a Telegram button, /approve, the app), so the
    ledger holds every gate answer in one place.

    Idempotent: a gate that was already decided - by the link page, or by
    another channel a moment earlier - is left alone and no second ledger
    row is written. That is what keeps one tap from being counted twice
    when a button and a link race."""
    if not card_id:
        return ""
    try:
        with _db() as conn:
            row = conn.execute("SELECT * FROM gates WHERE card=? "
                               "ORDER BY created_at DESC LIMIT 1",
                               (str(card_id),)).fetchone()
    except sqlite3.Error:                  # noqa: BLE001
        return ""
    if row is None:
        return ""
    if row["state"] != OPEN:
        return str(row["state"])
    principal = principal or Principal.system()
    now = time.time()
    want = APPROVED if granted else DENIED
    with _db() as conn:
        cur = conn.execute(
            "UPDATE gates SET state=?, choice=?, principal=?, reason=?, "
            "decided_at=? WHERE id=? AND state=?",
            (want, str(choice or ("once" if granted else "deny")),
             json.dumps(principal.as_dict()), _clean(reason)[:300], now,
             str(row["id"]), OPEN))
        changed = cur.rowcount == 1
    if changed:
        _ledger(str(row["id"]), want, principal,
                "approve" if granted else "deny", reason)
        return want
    return str(state(str(row["id"])))


def consume(gate_id: str, digest: str = "", reason: str = "",
            decision: str = "") -> bool:
    """True only when this gate was approved, for exactly this action, and
    is used now for the first time. Single use: a second call is False.
    `reason`/`decision` go on the "used" ledger row."""
    row = _by_id(gate_id)
    if row is None or row["state"] != APPROVED:
        return False
    if digest and row["digest"] and not hmac.compare_digest(
            str(row["digest"]), str(digest)):
        _ledger(str(gate_id), "refused", Principal.system(), "wrong_action")
        return False
    if float(row["expires_at"] or 0) <= time.time():
        _expire(row)
        return False
    with _db() as conn:
        cur = conn.execute("UPDATE gates SET state=? WHERE id=? AND state=?",
                           (USED, str(gate_id), APPROVED))
        ok = cur.rowcount == 1
    if ok:
        _ledger(str(gate_id), "used", Principal.system(), decision, reason)
    return ok


def approved(gate_id: str, digest: str = "") -> bool:
    """Read-only check: was this exact action approved and not yet used."""
    row = _by_id(gate_id)
    if row is None or row["state"] != APPROVED:
        return False
    if digest and row["digest"] and not hmac.compare_digest(
            str(row["digest"]), str(digest)):
        return False
    return float(row["expires_at"] or 0) > time.time()


# ---- secret entry -----------------------------------------------------

def open_secret_request(name: str, hosts: list, why: str = "",
                        ttl: int | None = None) -> dict:
    """Ask the owner for a secret by NAME. The model never sees the value:
    the link page takes it and writes it straight into solus/secrets.py."""
    name = str(name or "").strip()
    if name in _vault.names():
        raise ConsentError(f"a secret named {name} already exists")
    for g in open_gates():
        if g.get("kind") == "secret" and g.get("secret_name") == name:
            raise ConsentError(
                f"the owner already has an open link for {name}")
    summary = f"Save the secret {name}" + (f" ({_clean(why)[:120]})"
                                           if why else "")
    return open_gate("secret", summary, digest=action_digest("secret", name),
                     secret_name=name, hosts=list(hosts or []), ttl=ttl)


def submit_secret(token: str, value, hosts: list | None = None,
                  principal: Principal | None = None) -> dict:
    """The page's submit. Stores the value and answers with a name only;
    the value is never returned, logged or echoed anywhere."""
    principal = principal or Principal.link()
    row = _by_token(token)
    if row is None or row["kind"] != "secret":
        return {"outcome": "unknown"}
    now = time.time()
    with _db() as conn:
        cur = conn.execute(
            "UPDATE gates SET state=?, principal=?, decided_at=? "
            "WHERE id=? AND state=? AND expires_at>?",
            (USED, json.dumps(principal.as_dict()), now, str(row["id"]),
             OPEN, now))
        ok = cur.rowcount == 1
    if not ok:
        cur = _by_id(str(row["id"]))
        st = str(cur["state"]) if cur is not None else ""
        if cur is not None and st == OPEN:
            _expire(cur, now)
            st = EXPIRED
        return {"outcome": "expired" if st == EXPIRED else "already_answered",
                "gate": _pub(cur)}
    try:
        hosts_list = [h for h in (hosts or [])
                      if str(h).strip()] or json.loads(row["hosts"] or "[]")
        _vault.save(str(row["secret_name"]), value, hosts_list)
    except _vault.SecretError as e:
        # the gate stays spent: a refused save must be asked for again, and
        # the reason never carries the value
        _ledger(str(row["id"]), "refused", principal, "bad_secret", str(e))
        return {"outcome": "refused", "why": str(e),
                "gate": get(str(row["id"]))}
    except Exception:                      # noqa: BLE001 - never echo a value
        _ledger(str(row["id"]), "refused", principal, "bad_secret")
        return {"outcome": "refused", "why": "the value could not be saved",
                "gate": get(str(row["id"]))}
    _ledger(str(row["id"]), "secret_saved", principal, "saved")
    return {"outcome": "saved", "name": str(row["secret_name"]),
            "gate": get(str(row["id"]))}


# ---- show once (issue 100, piece 2) ------------------------------------
# A password Solus generated is shown to the owner on a one-time page and
# nowhere else. Same tokens, same TTL, same ledger as the other kinds: the
# gate holds the item's NAME and the digest of (name, rev), never the value.

def open_reveal(name: str, rev: int, ttl: int | None = None,
                hosts: list | None = None) -> dict:
    """Open a one-time page that shows the current value of NAME once, and
    only while the item is still at `rev`."""
    name = str(name or "").strip()
    if not _NAME_OK.fullmatch(name):
        raise ConsentError(f"secret names are {NAME_RULE}")
    try:
        rev = int(rev)
    except (TypeError, ValueError):
        raise ConsentError("rev must be a whole number")
    return open_gate("reveal", f"Show the new password for {name} once",
                     digest=action_digest("reveal", name, rev),
                     secret_name=name, hosts=list(hosts or []), ttl=ttl)


def reveal(token: str, principal: Principal | None = None) -> dict:
    """The page's POST. Spends the gate and returns the value ONCE.

    {"outcome": "shown", "name", "value"} on the first spend only. Afterwards
    already_answered; past the TTL expired; when the item changed again
    since the link was made, "stale" and nothing is shown. The value is never
    written to the gate, the ledger or an error."""
    principal = principal or Principal.link()
    if not isinstance(principal, Principal) or principal.source == "agent":
        # the model asked for the password to be made; it must never be the
        # one that opens it
        return {"outcome": "self_approval_refused"}
    row = _by_token(token)
    if row is None or row["kind"] != "reveal":
        return {"outcome": "unknown"}
    name = str(row["secret_name"])
    now = time.time()
    with _db() as conn:
        cur = conn.execute(
            "UPDATE gates SET state=?, principal=?, decided_at=? "
            "WHERE id=? AND state=? AND expires_at>?",
            (USED, json.dumps(principal.as_dict()), now, str(row["id"]),
             OPEN, now))
        ok = cur.rowcount == 1
    if not ok:
        cur = _by_id(str(row["id"]))
        st = str(cur["state"]) if cur is not None else ""
        if cur is not None and st == OPEN:
            _expire(cur, now)
            st = EXPIRED
        return {"outcome": "expired" if st == EXPIRED else "already_answered",
                "name": name}
    # the gate is spent before the value is read: a second open, or two at
    # once, can only lose the race, never show the value twice
    rev = _vault.rev_of(name)
    value = None
    if hmac.compare_digest(str(row["digest"] or ""),
                           action_digest("reveal", name, rev)):
        value = _vault.reveal_value(name, rev)
    if value is None:
        _ledger(str(row["id"]), "refused", principal, "stale")
        return {"outcome": "stale", "name": name}
    _ledger(str(row["id"]), "revealed", principal, "shown")
    return {"outcome": "shown", "name": name, "value": value}


# ---- reading the record -----------------------------------------------

def ledger(gate_id: str) -> list:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM ledger WHERE gate_id=? "
                            "ORDER BY seq", (str(gate_id),)).fetchall()
    return [dict(r) for r in rows]


def recent(limit: int = 20) -> list:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM ledger ORDER BY seq DESC "
                            "LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def open_gates() -> list:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM gates WHERE state=? "
                            "ORDER BY created_at DESC LIMIT 50",
                            (OPEN,)).fetchall()
    return [_pub(r) for r in rows]
