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

import re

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


def inspect(name: str, args, cfg=None) -> str | None:
    """The refusal for an outbound call, or None when it may leave.

    Both directions: a call that carries no credential and names no refused
    destination passes untouched, and a stored secret written as
    {{secret:NAME}} is a name, not a value, so it passes too (the store
    swaps it in later, on its own host)."""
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
        # ONE SENTENCE FOR BOTH CASES: a caller that declared nothing is not
        # "the host this tool declared" being wrong, it is a call that
        # declared no host at all (12-17)
        return (f"resolves to {ip}, a private address, and this call did not "
                "declare it")
    return ""


def resolve_addresses(host: str, declared: bool) -> tuple:
    """(every answer for this host, why not) - ONE RESOLUTION, TWO USES.

    The check needs the answers to judge them, and the connect needs ONE of
    them to pin: the second resolution at connect time is the hole (12-17), so
    the address the check approved is the address the socket goes to. Asking
    the resolver once and handing the answer to both is what makes those the
    same address rather than two answers that happen to agree.
    """
    import socket
    if not host:
        return [], "that address has no host"
    if host.lower() in METADATA_HOSTS:
        return [], f"{host} is the cloud metadata service"
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return [], ""          # nothing resolved: the connect itself will say
    seen = []
    for info in infos or ():
        ip = info[4][0] if len(info) > 4 else ""
        if not ip or ip in seen:
            continue
        seen.append(ip)
        _STATS["resolved"] += 1
        why = _addr_verdict(ip, declared)
        if why:
            return seen, why
    return seen, ""


def resolve_verdict(host: str, declared: bool) -> str:
    """'' when every answer for this host may be used, else why not."""
    return resolve_addresses(host, declared)[1]


def _pin_of(addresses) -> str:
    """The one address to connect to: the first IPv4 answer, else the first."""
    for ip in addresses or ():
        if ":" not in ip:
            return ip
    return addresses[0] if addresses else ""


class _PinnedBackend:
    """httpcore's network backend with the checked address pinned.

    THE SECOND RESOLUTION IS THE HOLE (12-17). The check resolves the name and
    judges the answer; httpx then resolves it again when it connects, so a name
    that answered public once can answer 127.0.0.1 the second time. This
    backend substitutes the checked address for the host it was asked to
    connect to, and nothing else: the Host header and the TLS server name stay
    the hostname, so the certificate is still checked against the name and the
    request is still routed by it.
    """

    def __init__(self, inner, host: str, ip: str):
        self._inner = inner
        self._host = (host or "").lower().rstrip(".")
        self._ip = ip

    def _target(self, host):
        h = (host or "").lower().rstrip(".")
        return self._ip if h == self._host else host

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        return await self._inner.connect_tcp(
            self._target(host), port, timeout=timeout,
            local_address=local_address, socket_options=socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options)

    async def sleep(self, seconds):
        return await self._inner.sleep(seconds)


def _pinned_transport(host: str, ip: str, **kw):
    """An httpx transport whose pool connects to the pinned address."""
    import httpcore
    import httpx
    try:
        make_ctx = httpx.create_ssl_context
    except AttributeError:                      # older/odd httpx
        from httpx._config import create_ssl_context as make_ctx
    transport = httpx.AsyncHTTPTransport(**kw)
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=make_ctx(verify=True, trust_env=False),
        network_backend=_PinnedBackend(httpcore.AnyIOBackend(), host, ip))
    return transport


def check_addresses(url: str, allowed=None) -> tuple:
    """(why, host, declared, answers) - the check AND the answer it judged.

    ONE RESOLUTION PER REQUEST (12-17). `check` used to resolve and throw the
    answers away, and `guarded_get` resolved again to pin - so a name that
    answered one address for the check could answer another for the pin, which
    is the rebinding hole rebuilt inside the fix. The answers handed back here
    are the ones the verdict was made on, and they are what the socket is
    pinned to.
    """
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return "that is not an http(s) address", "", False, []
    _STATS["checks"] += 1
    why = netpolicy.blocked(u)
    if why:
        return why, "", False, []
    host = netpolicy.host_of(u)
    declared = _declared(host, allowed)
    # THE ANSWER FIRST: a link-local or metadata address is refused whatever
    # was declared, and saying so is more use than "not on the list"
    answers, why = resolve_addresses(host, declared)
    if why:
        return why, host, declared, answers
    if allowed and not declared:
        # A TOOL IS HELD TO ITS OWN LIST: declaring one host and reaching
        # another is the declaration being ignored, not a network fault.
        return (f"{host} is not one of the hosts this tool declared "
                f"({', '.join(sorted(str(a) for a in allowed))})"), host, \
            declared, answers
    return "", host, declared, answers


def check(url: str, allowed=None) -> str:
    """'' when this URL may be fetched, else the plain reason it may not."""
    return check_addresses(url, allowed)[0]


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
        # THE ADDRESS THE CHECK JUDGED IS THE ADDRESS THE SOCKET GOES TO
        # (12-17): one resolution, its answers judged, and the same answers
        # pinned into the transport below.
        why, host, declared, answers = check_addresses(target, allowed)
        if why:
            raise _refuse(target, why, hop=hop)
        record("GET", target, "allowed", hop=hop)
        if target in seen:
            raise EgressRefused(
                f"I stopped following redirects: {netpolicy.host_of(target)} "
                "sent me back to a page I had already checked.", "loop")
        seen.add(target)
        pin = _pin_of(answers)
        kw = {"timeout": httpx.Timeout(timeout, connect=10),
              "follow_redirects": False, "headers": headers or {}}
        transport = None
        if pin:
            try:
                transport = _pinned_transport(host, pin)
            except Exception:                  # noqa: BLE001 - say it, do not skip
                transport = None
        if transport is None:
            # WITHOUT THE PIN THERE IS NO REBINDING PROTECTION, so a fetch that
            # cannot pin is refused rather than run on the hope that the second
            # resolution agrees with the first.
            raise _refuse(target, "could not pin the address it resolved to",
                          hop=hop)
        async with httpx.AsyncClient(transport=transport, **kw) as c:
            r = await c.get(target)
            # THE BELT (12-17): the pin is the version-sensitive part, so the
            # name is resolved once more after the response and a different
            # answer is a refusal, not a page.
            again, _ = resolve_addresses(host, declared)
            if set(again) != set(answers):
                raise _refuse(
                    target,
                    "changed address while I was reading it ("
                    + ", ".join(answers or ("nothing",)) + " then "
                    + ", ".join(again or ("nothing",)) + ")", hop=hop)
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
