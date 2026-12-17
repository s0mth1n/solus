"""Egress: what an outbound call says, and where the connection may go.

Two halves, one module.

1. INSPECTION, before a call leaves the app (inspect): the arguments of an
   outbound tool are checked for credential shapes and for a destination the
   network policy refuses, so a value leaves whole or not at all.

2. THE GUARD, on the connection itself (check, guarded_get): a host list is
   not an inspector, so three things a list cannot see are checked here.
   - A REDIRECT. httpx follows a 302 anywhere; the host that was checked is
     the host that was asked for, not the host that answered. Every hop is
     checked, and a hop the tool did not declare is refused.
   - A DNS ANSWER. A listed name that resolves to a link-local address
     (169.254.169.254 and friends) or into a private network is a way to
     reach something that never agreed to be reachable. Every answer is
     checked before the connection is made.
   - A PROCESS. A shell command gets the network only through the sandbox's
     netns (solus/shellrun.py); when no sandbox can be proven, the command
     that wants the network is refused rather than handed the host's.

   Two rules decide the addresses: link-local, unspecified, multicast,
   reserved and the metadata service are refused whatever was declared;
   loopback and private ranges are refused unless the caller declared that
   host (a page on the local network, a test server), which is what makes a
   redirect or a DNS answer landing there from a host it did NOT name a
   refusal rather than a surprise.

   What is recorded is what was ASKED FOR and what was refused: method,
   host, path without its query, the reason. Never a body, never a query
   string, never the page.

   Cost: nothing on a turn that does not touch the network. No check runs
   unless a network tool runs, and ipaddress/socket are imported inside the
   check.

Original module docstring follows.

Inspection of an outbound tool call before it leaves the app.

A reply on its way out is already checked (redact.scrub_messages,
redact_egress). A tool call is the other way a value leaves, and it left
whole: a fetch URL with a password in it, a search query built from a key,
a browser call that types a token into a page, an MCP call to a host the
network policy refuses. So an outbound call is read before it runs: its
arguments are checked for credential shapes and for a destination the
network policy refuses, and the call is refused with a reason instead of
sent.

Sources (see NOTICE and docs/PROVENANCE.md):
  - invariantlabs-ai/invariant (Apache-2.0): invariant/analyzer/stdlib/
    invariant/detectors/secrets.py and invariant/analyzer/runtime/utils/
    secrets.py - a detector run over the data of a call before the call is
    allowed, and the vendor pattern table.
  - the destination rules are solus/netpolicy.py's own (net.allow and
    net.deny, deny wins, subdomains follow their host).
The credential shapes themselves come from redact.py, so the same value is
recognised on every path it can leave by.
"""
from __future__ import annotations

import os
import re
import shlex

from . import netpolicy
from .redact import hold_placeholders, redact_credentials

# tools whose call leaves the box: the web, a page driven by the browser, a
# message, a calendar, another program over MCP
OUTBOUND = frozenset({"web_fetch", "web_search", "web_research",
                      "mail_send", "calendar_manage", "mail_draft"})
OUTBOUND_PREFIXES = ("browser_", "phone_", "mcp__")

_URL = re.compile(r"(?i)\b(?:https?|ftps?|wss?)://[^\s'\"<>]+")
_HOSTNAME = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$")


def is_outbound(name: str) -> bool:
    name = str(name or "")
    return name in OUTBOUND or name.startswith(OUTBOUND_PREFIXES)


def _strings(value, path="args"):
    """Every string in the arguments with the path it sits at, so a refusal
    can name the field."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _strings(v, f"{path}[{i}]")


def _destination(value: str) -> str | None:
    """The first destination in a value the network policy refuses, with the
    policy's own reason."""
    for url in _URL.findall(value or ""):
        why = netpolicy.blocked(url)
        if why:
            return why
    bare = (value or "").strip().rstrip("/")
    if _HOSTNAME.match(bare.lower()) and " " not in bare:
        why = netpolicy.blocked("https://" + bare)
        if why:
            return why
    return None


# ---- shell egress: where a command's own words would send data (row 59, 12-17)
# PORTED FROM block/goose, crates/goose/src/security/egress_inspector.rs:
# extract_destinations, detect_direction and extract_domain_from_url. Their
# inspector is a LOGGER - it ends in InspectionAction::Allow and writes one
# event per destination - and that is the right model for a shell command,
# where a URL can be mentioned without being touched ("echo see https://x").
# So the port records, and refuses only where our own rules already did: a
# destination the network policy refuses, or a literal credential, and only
# when the command's direction is OUTBOUND. Nothing new can be refused.
_URL_ANY = re.compile(r"(?i)(https?|ftp)://[^\s'\"<>|;&)]+")
_GIT_SSH = re.compile(r"git@([^:\s]+):([^\s'\"]+)")
_S3 = re.compile(r"s3://([^/\s'\"]+)(/[^\s'\"]*)?")
_GCS = re.compile(r"gs://([^/\s'\"]+)(/[^\s'\"]*)?")
_SCP = re.compile(r"(?:scp|rsync)\s+.*?(?:\S+@)?([a-zA-Z0-9][\w.-]+):")
_SSH = re.compile(r"ssh\s+(?:-\w+\s+\S+\s+)*(?:\S+@)?([a-zA-Z0-9][\w.-]+)")
_DOCKER = re.compile(r"docker\s+(?:push|login)\s+(?:--\S+\s+)*([^\s'\"]+)")
_GENERIC_NET = re.compile(
    r"(?i)\b(fetch|nc|ncat|netcat|ftp|sftp|socat|httpie|xh)\b[^\n]*?"
    r"\b((?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]*[a-zA-Z0-9])?\.)+[a-zA-Z]{2,})\b")
_NPM_PUBLISH = re.compile(r"(?:^|[;&|]\s*|\n)\s*npm\s+publish(?:\s|$)")
_CARGO_PUBLISH = re.compile(r"(?:^|[;&|]\s*|\n)\s*cargo\s+publish(?:\s|$)")
_CURL_UPLOAD = re.compile(
    r"(?i)\bcurl\b.*(-X\s*(POST|PUT|PATCH)|--data|--data-raw|--data-binary"
    r"|-d\s|-F\s|--form|--upload-file|-T\s)")
_WGET_UPLOAD = re.compile(r"(?i)\bwget\b.*(--post-data|--post-file|--body-data"
                          r"|--body-file)")

OUTBOUND_DIRECTION = "outbound"


def _domain_of(url: str) -> str:
    """The host of a URL, the way their extract_domain_from_url reads it."""
    after = url.split("://", 1)[-1]
    authority = after.split("/")[0]
    host_port = authority.split("@")[-1]
    if "[" in host_port:
        return host_port.split("]")[0].lstrip("[")
    return host_port.split(":")[0]


def shell_destinations(command: str) -> list:
    """Every destination a shell command names, as {kind, destination, domain}.

    Their kinds, kept because they are what makes a record readable: a url, a
    git remote, an s3 or gcs bucket, an scp target, an ssh target, a docker
    registry, a generic network command's host, and a package publish (which
    names the registry the tool would publish to, not a host in the text).
    """
    text = str(command or "")
    found, seen = [], set()

    def add(kind, destination, domain):
        key = (domain or "").lower()
        if key and key in seen:
            return
        if key:
            seen.add(key)
        found.append({"kind": kind, "destination": destination,
                      "domain": domain})

    for m in _URL_ANY.finditer(text):
        add("url", m.group(0), _domain_of(m.group(0)))
    for m in _GIT_SSH.finditer(text):
        add("git_remote", m.group(0), m.group(1))
    for m in _S3.finditer(text):
        add("s3_bucket", m.group(0), f"{m.group(1)}.s3.amazonaws.com")
    for m in _GCS.finditer(text):
        add("gcs_bucket", m.group(0),
            f"{m.group(1)}.storage.googleapis.com")
    for m in _SCP.finditer(text):
        add("scp_target", m.group(0), m.group(1))
    for m in _SSH.finditer(text):
        if not m.group(1).startswith("-"):
            add("ssh_target", m.group(0), m.group(1))
    for m in _DOCKER.finditer(text):
        target = m.group(1)
        add("docker_registry", target, target.split("/")[0])
    for m in _GENERIC_NET.finditer(text):
        add("generic_network", m.group(0), m.group(2))
    if _NPM_PUBLISH.search(text):
        add("package_publish", "npm publish", "registry.npmjs.org")
    if _CARGO_PUBLISH.search(text):
        add("package_publish", "cargo publish", "crates.io")
    return found


def detect_direction(command: str) -> str:
    """outbound, inbound or unknown for a shell command, from their table.

    THIS IS THE FACT THAT MAKES AN EGRESS RECORD USEFUL: reading a page and
    sending his data out are the same shape of command otherwise, and only the
    direction tells them apart. Unknown is a real answer and is never a block.
    """
    low = str(command or "").lower()
    if "git push" in low or "git remote add" in low:
        return "outbound"
    if "git clone" in low or "git pull" in low or "git fetch" in low:
        return "inbound"
    if "gh repo create" in low or "gh repo fork" in low:
        return "outbound"
    if _CURL_UPLOAD.search(command or "") or _WGET_UPLOAD.search(command or ""):
        return "outbound"
    for verb in ("npm publish", "cargo publish", "pip upload", "twine upload",
                 "gem push"):
        if verb in low:
            return "outbound"
    if "docker push" in low:
        return "outbound"
    if "docker pull" in low:
        return "inbound"
    if "scp " in low or "rsync " in low:
        parts = (command or "").split()
        if parts:
            # a remote DESTINATION is the last word carrying a colon
            return "outbound" if ":" in parts[-1] else "inbound"
    if "curl " in low or "wget " in low:
        return "inbound"
    return "unknown"


# The flags that make a command READ a local file and send it. Their operand is
# the upload source: `-d @file`, `--data-binary @file`, `-F name=@file`,
# `--upload-file file`, `-T file`, wget's `--post-file` / `--body-file`.
_UPLOAD_SOURCES = (
    re.compile(r"(?i)\bcurl\b[^\n]*?(?:-d|--data|--data-raw|--data-binary"
               r"|-F|--form|--upload-file|-T)[ \t]*@?([^\s'\";|&]+)"),
    re.compile(r"(?i)\bwget\b[^\n]*?(?:--post-file|--body-file)[ \t]*@?"
               r"([^\s'\";|&]+)"),
)


def upload_sources(command: str) -> list:
    """The local files a command uploads, as written in it.

    Only the flags that read a file: a `-d 'text=hi'` form is data the command
    carries, not a file it opens, and treating it as one would refuse ordinary
    work.
    """
    out = []
    for pattern in _UPLOAD_SOURCES:
        for m in pattern.finditer(str(command or "")):
            source = m.group(1).strip()
            if not source or source.startswith("-") or "=" in source:
                continue
            out.append(source)
    return out


def _protected_upload(command: str, cfg) -> str:
    """The reason an upload source is one the shell already refuses to read.

    THE PATH IS RESOLVED BY THE RULE ITSELF, NOT BY STRING MATCHING (12-17):
    each source is realpath'd and then handed to deny.refuse_command as a
    `cat`, which is the same check the shell runs on a read. A source inside the
    data dir, the secrets store or ~/.ssh is therefore refused here for the
    reason it is refused there, and `../` or a symlink cannot walk past it.
    A runtime-built source (`@$(echo ...)`) is not visible to a static read, and
    that limit is named in the test rather than hidden.
    """
    from . import deny
    for source in upload_sources(command):
        try:
            path = os.path.realpath(os.path.expanduser(source))
        except (OSError, ValueError):
            continue
        why = deny.refuse_command(f"cat {shlex.quote(path)}", cfg)
        if why:
            return why
    return ""


_SHELL_TOOLS = frozenset({"shell", "execute_code"})
_SHELL_ARG_KEYS = ("command", "cmd", "script", "input", "code")


def _shell_command(args) -> str:
    if not isinstance(args, dict):
        return ""
    for key in _SHELL_ARG_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def inspect_shell(name: str, args, cfg=None) -> str | None:
    """Record what a shell command's words would send, and refuse only what we
    already refuse: a refused destination or a literal credential, and only
    when the command's own direction is outbound.

    A mention is not a send. `echo "see https://x"` is direction unknown and is
    recorded, never refused - which is why the direction check sits in front of
    both rules rather than beside them.
    """
    command = _shell_command(args)
    if not command:
        return None
    destinations = shell_destinations(command)
    direction = detect_direction(command)
    if direction == OUTBOUND_DIRECTION and not destinations:
        # a push or a publish with no host in the text still leaves the box;
        # their extractor drops it, and a record that says "outbound, no
        # destination named" is more useful than silence
        destinations = [{"kind": "implicit", "destination": command[:80],
                         "domain": ""}]
    for dest in destinations:
        try:
            record("shell", dest["destination"],
                   "outbound" if direction == OUTBOUND_DIRECTION else direction,
                   dest["kind"])
        except Exception:          # noqa: BLE001 - a record never blocks
            pass
    if direction != OUTBOUND_DIRECTION:
        return None
    for dest in destinations:
        if not dest["domain"]:
            continue               # nothing to judge: recorded, not refused
        url = dest["destination"] if dest["kind"] == "url" else (
            "https://" + dest["domain"])
        why = netpolicy.blocked(url)
        if why:
            return (f"refused: this {name} command would send to a "
                    f"destination the network policy refuses ({why}), and "
                    f"the command names it. Nothing was run.")
    # AN UPLOAD OF A FILE THE SHELL MAY NOT READ IS REFUSED (12-17): the path
    # is resolved and judged by the deny rule itself, so this agrees with a
    # decision already made rather than inventing a second protected set.
    why = _protected_upload(command, cfg)
    if why:
        return (f"refused: this {name} command uploads a file the shell "
                f"already refuses to read ({why}). Nothing was run.")
    held = hold_placeholders(command)[0]
    if redact_credentials(held) != held:
        return (f"refused: this {name} command sends what looks like a "
                "credential out, so it was not run. A stored secret is named "
                "as {{secret:NAME}}, never written out.")
    return None


def inspect(name: str, args, cfg=None) -> str | None:
    """The refusal for an outbound call, or None when it may leave.

    Both directions: a call that carries no credential and names no refused
    destination passes untouched, and a stored secret written as
    {{secret:NAME}} is a name, not a value, so it passes too (the store
    swaps it in later, on its own host)."""
    if str(name or "") in _SHELL_TOOLS:
        # THE SHELL IS A SURFACE TOO (row 59, 12-17): before this, a curl, a
        # git push, an scp, an npm publish or a docker push inside a command
        # was never inspected at all.
        return inspect_shell(str(name), args, cfg)
    if not is_outbound(name):
        return None
    if not isinstance(args, dict):
        return None
    for path, value in _strings(args):
        if not value:
            continue
        # the second value hold_placeholders returns was never read: the
        # destination check and the credential scrub both run on held_text,
        # and a placeholder is a name the store swaps in later, so nothing
        # here needs to know whether one was present (main 12-16)
        held_text = hold_placeholders(value)[0]
        why = _destination(held_text)
        if why:
            return (f"refused: {name} would send to a destination the "
                    f"network policy refuses ({why}), and the argument is "
                    f"{path}. Nothing was sent.")
        scrubbed = redact_credentials(held_text)
        if scrubbed != held_text:
            return (f"refused: {path} in this {name} call carries what "
                    "looks like a credential, so the call was not sent. A "
                    "stored secret is named as {{secret:NAME}}, never "
                    "written out.")
    return None


# ---------------------------------------------------------------- the guard

# where the cloud metadata service lives: never reachable, declared or not
METADATA_HOSTS = ("metadata.google.internal", "metadata.goog",
                  "instance-data", "metadata")
METADATA_ADDRS = ("169.254.169.254", "fd00:ec2::254")

_RECORDS: list = []
_MAX_RECORDS = 200
_STATS = {"checks": 0, "refused": 0, "resolved": 0}


class EgressRefused(Exception):
    """A connection that is not allowed, with the line the owner reads."""

    def __init__(self, text: str, why: str = "refused"):
        super().__init__(text)
        self.text = text
        self.why = why


def _plain_url(url: str) -> str:
    """The URL as it may be recorded: no query, no fragment, no credentials."""
    u = str(url or "").strip()
    u = re.sub(r"^([a-z][a-z0-9+.-]*://)[^/@]*@", r"\1", u, flags=re.I)
    u = u.split("#", 1)[0]
    return u.split("?", 1)[0]


def _declared(host: str, allowed) -> bool:
    """Is this host one the caller declared? A rule covers its subdomains."""
    if not allowed:
        return False
    h = (host or "").lower().rstrip(".")
    for rule in allowed:
        r = str(rule or "").strip().lower().lstrip("*.").rstrip(".")
        if not r:
            continue
        if h == r or h.endswith("." + r):
            return True
    return False


def _addr_verdict(ip: str, declared: bool) -> str:
    """'' when this answer may be used, else why not."""
    import ipaddress
    if ip in METADATA_ADDRS:
        return f"resolves to {ip}, the cloud metadata address"
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return f"resolves to {ip}, which is not an address I can judge"
    if a.is_link_local:
        return f"resolves to {ip}, a link-local address"
    if a.is_unspecified or a.is_multicast or a.is_reserved:
        return f"resolves to {ip}, an address I never connect to"
    if a.is_loopback or a.is_private:
        if declared:
            return ""      # the tool named this host: that is the grant
        return (f"resolves to {ip}, a private address, and it was not the "
                "host this tool declared")
    return ""


def resolve_verdict(host: str, declared: bool) -> str:
    """'' when every answer for this host may be used, else why not."""
    import socket
    if not host:
        return "that address has no host"
    if host.lower() in METADATA_HOSTS:
        return f"{host} is the cloud metadata service"
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return ""              # nothing resolved: the connect itself will say
    seen = []
    for info in infos or ():
        ip = info[4][0] if len(info) > 4 else ""
        if not ip or ip in seen:
            continue
        seen.append(ip)
        _STATS["resolved"] += 1
        why = _addr_verdict(ip, declared)
        if why:
            return why
    return ""


def check(url: str, allowed=None) -> str:
    """'' when this URL may be fetched, else the plain reason it may not."""
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return "that is not an http(s) address"
    _STATS["checks"] += 1
    why = netpolicy.blocked(u)
    if why:
        return why
    host = netpolicy.host_of(u)
    declared = _declared(host, allowed)
    # THE ANSWER FIRST: a link-local or metadata address is refused whatever
    # was declared, and saying so is more use than "not on the list"
    why = resolve_verdict(host, declared)
    if why:
        return why
    if allowed and not declared:
        # A TOOL IS HELD TO ITS OWN LIST: declaring one host and reaching
        # another is the declaration being ignored, not a network fault.
        return (f"{host} is not one of the hosts this tool declared "
                f"({', '.join(sorted(str(a) for a in allowed))})")
    return ""


def record(method: str, url: str, verdict: str, why: str = "",
           hop: int = 0) -> dict:
    """One line of the egress record: what was asked for, what happened."""
    entry = {"method": (method or "GET").upper(), "url": _plain_url(url),
             "host": netpolicy.host_of(url), "verdict": verdict, "why": why,
             "hop": int(hop)}
    _RECORDS.append(entry)
    if len(_RECORDS) > _MAX_RECORDS:
        del _RECORDS[:len(_RECORDS) - _MAX_RECORDS]
    if verdict == "refused":
        _STATS["refused"] += 1
    return entry


def records() -> list:
    return list(_RECORDS)


def stats() -> dict:
    return dict(_STATS)


def reset() -> None:
    """For tests: forget the record and the counters."""
    _RECORDS.clear()
    for k in _STATS:
        _STATS[k] = 0


def _refuse(url: str, why: str, hop: int = 0) -> EgressRefused:
    record("GET", url, "refused", why, hop=hop)
    host = netpolicy.host_of(url) or _plain_url(url)
    if hop:
        text = (f"I did not follow that redirect (hop {hop}): {host} {why}.")
    else:
        text = f"I did not connect: {host} {why}."
    return EgressRefused(text, "address" if "resolve" in why else "host")


async def guarded_get(url: str, *, allowed=None, timeout: float = 15,
                      headers=None, max_hops: int = 5):
    """GET, checking the URL and EVERY redirect hop before it is fetched.

    Raises EgressRefused with a plain line instead of connecting. Returns the
    final response; its body is the caller's business, never the record's.
    """
    import httpx
    hop, seen = 0, set()
    target = url
    while True:
        why = check(target, allowed)
        if why:
            raise _refuse(target, why, hop=hop)
        record("GET", target, "allowed", hop=hop)
        if target in seen:
            raise EgressRefused(
                f"I stopped following redirects: {netpolicy.host_of(target)} "
                "sent me back to a page I had already checked.", "loop")
        seen.add(target)
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=10),
                follow_redirects=False, headers=headers or {}) as c:
            r = await c.get(target)
        if r.status_code in (301, 302, 303, 307, 308):
            nxt = str(r.headers.get("location") or "").strip()
            if not nxt:
                return r
            hop += 1
            if hop > max_hops:
                record("GET", target, "refused", "too many redirects",
                       hop=hop)
                raise EgressRefused(
                    "I stopped following redirects: more than "
                    f"{max_hops} hops from {netpolicy.host_of(url)}.", "hops")
            target = str(httpx.URL(target).join(nxt))
            continue
        return r
