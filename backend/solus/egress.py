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

import asyncio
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

# TOOLS THAT HAND A LOCAL FILE TO SOMETHING OUTSIDE THE BOX (12-20). The
# outbound set is by name and by prefix, and two of these are neither:
# drive_upload and the mailbox's send take a path and put those bytes where he
# cannot see them. They are listed rather than made outbound wholesale,
# because "outbound" also turns on the destination and credential reading, and
# that is a question about what the call says, not about a file it carries.
FILE_OUT = frozenset({"drive_upload", "mail_send", "mail_draft",
                      "mailbox_send"})

# THE ARGUMENTS THAT NAME A LOCAL FILE. A key that is not here is prose: a
# body saying "I read out/notes.txt" is a sentence about a file, and a
# sentence is not the file leaving. `attach` is what the mail tools call it;
# `attachments` is what they were first written with, and a caller that
# remembers the older spelling must not be the one that gets through.
_FILE_ARG_KEYS = frozenset({"attach", "attaches", "attached", "attachment",
                            "attachments", "file", "files", "path", "paths",
                            "source", "src"})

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
# A FLAG THAT ALWAYS NAMES A FILE IT OPENS: -T/--upload-file, and wget's
# --post-file/--body-file (which may be written --post-file=/path or with a
# space).
_UPLOAD_FILES = (
    re.compile(r"(?i)\bcurl\b[^\n]*?(?:--upload-file|-T)[ \t]*@?([^\s;|&]+)"),
    re.compile(r"(?i)\bwget\b[^\n]*?(?:--post-file|--body-file)[ \t]*=?@?"
               r"([^\s;|&]+)"),
)

# A FLAG WHOSE VALUE MAY NAME ONE, and the "=" is the FORM FIELD's, not a
# key=value pair: `-F file=@/path` and `-F file=</path` read a file, `-F
# file=hello` is data. The first cut dropped every capture containing "=",
# which was right for `-d key=value` and blind for the form and for
# `--post-file=/path` - measured on 13b37421, `curl -F
# file=@/etc/solus/solus.env` returned None and nothing was seen at all.
_UPLOAD_FORMS = (
    re.compile(r"(?i)\bcurl\b[^\n]*?(?:-F|--form)[ \t]*([^\s;|&]+)"),
)

# A FLAG THAT CARRIES DATA, unless the value starts with @ (curl reads that
# file): `-d key=value` is data the command carries and is never a file.
_UPLOAD_DATA = (
    re.compile(r"(?i)\bcurl\b[^\n]*?(?:-d|--data|--data-raw|--data-binary)"
               r"[ \t]*(@[^\s;|&]+)"),
)


def _file_of(value: str) -> str:
    """The file a flag's value names, or "" when the value is data.

    Quoting is stripped before the check, because `-F 'file=@"/etc/x"'` is the
    same upload as the unquoted one and a rule that only sees the unquoted
    shape is a rule with a spelling it cannot read.
    """
    v = str(value or "").strip().strip("'\"")
    if "=" in v:
        v = v.split("=", 1)[1]
    v = v.strip().strip("'\"").lstrip("@<").strip().strip("'\"")
    return v


def upload_sources(command: str) -> list:
    """The local files a command uploads, as written in it.

    Three kinds of flag, because they mean three different things: one always
    names a file it opens, one may (`-F name=@path`) and one carries data
    (`-d key=value`) unless the value is `@path`. A `-d 'text=hi'` form is
    data, not a file, and treating it as one would refuse ordinary work; a
    `-F file=@path` form is a file, and dropping it because of the "=" is the
    blind spot this function had (12-17).

    WHAT THIS DOES NOT SEE, and it is the important half (12-17, measured).
    Three layers hold this, and they are complementary rather than redundant:
      1. THIS FUNCTION catches a path glued to a flag (`-T path`, `-F n=@path`,
         `-d @path`). It is the narrow net, and it exists because deny's
         tokenizer cannot see a path written as `file=@/etc/x`.
      2. deny.refuse_command catches a path written as a TOKEN anywhere in the
         command - scp, rsync, `nc host < file`, `tar cz ~/.ssh | ...`,
         `cat file > /dev/tcp/...`, `ssh host 'cat >' < file`, mail, python -c
         with an absolute path. Every one of those is measured as refused by
         deny and NOT by this function, which is why this function does not
         need a list of commands.
      3. THE FILE PERMISSIONS catch what neither can see: a path assembled at
         runtime. `tar cz -C /home/sandbox .solus.env | nc host 1` names the
         directory in one argument and the name in another, so neither token is
         a denied place; a path that arrives from the environment
         (`curl -T "$f"`) is a literal `$f` to this function. Those are caught
         by the shell identity not being able to read the file at all, and that
         is the layer that holds whatever the command text says. See
         tests/test_upload_limit_and_the_layer_that_holds.py.
    A parser that resolved all three shapes is an arms race, not a boundary.
    """
    text = str(command or "")
    out = []

    def keep(source: str) -> bool:
        """A source worth asking deny about: not empty, not a flag, not a URL
        and not `-`.

        THE URL IS NOT A FILE (12-17). `xargs -a <path> curl -T http://h/` puts
        a URL where the flag's file would be, and extracting it as a source was
        wrong in the harmless direction - realpath turns it into a path deny
        does not refuse, so nothing was refused by accident. It is exactly the
        kind of wrong that becomes a false refusal the day a URL realpaths onto
        something, so it is dropped here. `-` is curl's stdin.
        """
        if not source or source.startswith("-"):
            return False
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", source):
            return False
        return True

    for pattern in _UPLOAD_FILES:
        for m in pattern.finditer(text):
            source = _file_of(m.group(1))
            if keep(source):
                out.append(source)
    for pattern in _UPLOAD_FORMS:
        for m in pattern.finditer(text):
            raw = str(m.group(1) or "")
            if "=@" not in raw and "=<" not in raw:
                continue          # -F name=value: data the command carries
            source = _file_of(raw)
            if keep(source):
                out.append(source)
    for pattern in _UPLOAD_DATA:
        for m in pattern.finditer(text):
            source = _file_of(m.group(1))
            if keep(source):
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


def _named_files(value, where="args", key=""):
    """Every (argument, the path it names) for an argument whose name says it
    is a local file, at any depth: a list of paths under `attach` and a list
    of {"path": ...} objects are the same question asked two ways."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _named_files(v, f"{where}.{k}", str(k).lower())
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _named_files(v, f"{where}[{i}]", key)
    elif isinstance(value, str) and key in _FILE_ARG_KEYS and value.strip():
        yield where, value


def inspect_files(name: str, args, cfg=None) -> str | None:
    """The refusal for a call that would hand a local file to something
    outside the box, or None.

    THE DENY LIST IS CONSULTED ON THE WAY OUT, AND IT IS STRICTER THERE
    (12-20). On the way in there are three checks with three exemptions, and
    on a front turn all three answer yes: tools._private_guard returns None by
    design ("the front is the owner's own context"), tools._confine_tool
    allows everything under the data root, and tools._scratch_guard has no
    scratch to compare against. So mail_send, mail_draft and drive_upload
    could each name data/solus.env - the config with the keys in it - and the
    only thing in the way was an approval card that names the file. A card is
    a warning he has to read; this is a refusal that does not depend on him
    spotting a name on one, and it holds when the file is named by something
    he did not write - a message body, a page, a task brief.

    The path is resolved against the data root first, because that is where
    every file tool resolves a relative path (tools.read_path), and the
    judgement is then deny.refuse's own, so the sentence is the deny rule's
    rather than a second opinion written here. A symlink or a `..` is resolved
    by that rule, not by string matching.
    """
    from . import deny
    if not isinstance(args, dict):
        return None
    if not (is_outbound(name) or str(name or "") in FILE_OUT):
        return None
    root = str(getattr(cfg, "data_dir", "") or "")
    for where, named in _named_files(args):
        path = named
        if root and not os.path.isabs(os.path.expanduser(path)):
            path = os.path.join(root, path)
        why = deny.refuse(path, cfg, data_root=root or None)
        if why:
            return (f"refused: this {name} call would hand {named} to "
                    f"something outside the box ({where}). {why} Nothing was "
                    "sent.")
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
    # A FILE THAT NO TOOL MAY READ DOES NOT LEAVE (12-20). Judged before the
    # outbound question, because a tool that carries a file out need not be
    # outbound by name: drive_upload is not, and a tool added next inherits
    # this without having to remember it.
    why = inspect_files(str(name), args, cfg)
    if why:
        return why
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
_STATS = {"checks": 0, "refused": 0, "resolved": 0, "log_failures": 0}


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
    """The first address to try: the first IPv4 answer, else the first."""
    for ip in addresses or ():
        if ":" not in ip:
            return ip
    return addresses[0] if addresses else ""


def _pin_list(addresses) -> list:
    """EVERY judged address, IPv4 first, in the order they will be tried.

    ONE ADDRESS WAS NOT ENOUGH (12-17). The first cut pinned `_pin_of` - a
    single answer - so a host with several public answers lost the fallback the
    plain connect had: if the first answer was down, the fetch failed instead
    of trying the second, and every multi-answer host on a bad day was a failed
    page. All the answers here were judged by the same resolution, so trying
    them in turn is still a pin: nothing outside this list can be reached.
    """
    v4 = [ip for ip in addresses or () if ":" not in ip]
    v6 = [ip for ip in addresses or () if ":" in ip]
    return v4 + v6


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

    def __init__(self, inner, host: str, ips):
        self._inner = inner
        self._host = (host or "").lower().rstrip(".")
        self._ips = [ip for ip in (ips or []) if ip]

    def _targets(self, host) -> list:
        h = (host or "").lower().rstrip(".")
        return self._ips if h == self._host else []

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        targets = self._targets(host)
        if not targets:
            return await self._inner.connect_tcp(
                host, port, timeout=timeout, local_address=local_address,
                socket_options=socket_options)
        # THE JUDGED ADDRESSES IN TURN: every one of them was judged by the
        # resolution the pin came from, so a dead first answer costs a connect
        # rather than the page.
        import httpcore
        last = None
        for ip in targets:
            try:
                return await self._inner.connect_tcp(
                    ip, port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                last = e
        raise last if last is not None else httpcore.ConnectError(
            "no pinned address to connect to")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options)

    async def sleep(self, seconds):
        return await self._inner.sleep(seconds)


def _pinned_transport(host: str, ips, **kw):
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
        network_backend=_PinnedBackend(httpcore.AnyIOBackend(), host, ips))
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


async def acheck(url: str, allowed=None) -> str:
    """`check` off the event loop (12-17).

    THE RESOLUTION IS A BLOCKING CALL. The loop thread sits inside
    `socket.getaddrinfo` until the resolver answers, so every other coroutine
    on the box - a turn, a reminder, the heartbeat, the Telegram poll - waits
    with it for the length of the resolver's own timeout. browser.py already
    had this exact fix for its own copy of the check (`acheck_url`, the 12-08
    loop-freeze hunt); this is the same fix for the one predicate every other
    path now asks.
    """
    return (await asyncio.to_thread(check_addresses, url, allowed))[0]


# ------------------------------------------------- the durable record (12-17)
# THE IN-MEMORY LIST DIES WITH THE PROCESS, and a refusal is exactly the moment
# someone wants the record. So each entry is also appended to a file.
#
# PORTED FROM TWO PEERS THAT AGREE ON THE MECHANISM, rather than invented:
#   - nullclaw/nullclaw src/audit/audit_log.zig (read whole, 6,017 bytes): an
#     append-only JSONL file, one write per line, and the "sent" line is written
#     BEFORE the external call "so users can review this file to verify exactly
#     what metadata left their machine, even when a later verdict write fails".
#   - zeroclaw-labs/zeroclaw docs/security/audit-logging.md (read whole, 4,848
#     bytes): the log opened with create(true).append(true), one writeln! per
#     event, size-capped rotation renaming audit.log -> audit.log.1 -> ...
# Neither keeps a trail of every egress attempt, so the fields are ours; the
# MECHANISM is theirs.
#
# WHAT IT IS NOT: no body, no query string, no page, no headers - the same
# promise the in-memory entry keeps. The file names hosts, paths and the reason
# a thing was refused, which is a map of what this box reaches for, so it is
# created 0600.
#
# GROWTH: at _LOG_MAX_BYTES the file is rotated to .1, .1 to .2, and the oldest
# (.3) is DELETED - so the record silently gets shorter at the far end. That is
# the trade: a bounded file that always exists, rather than an unbounded one
# that eventually fills the disk. Keep the number in step with _LOG_KEEP.
#
# A WRITE FAILURE NEVER BREAKS THE TURN: a full disk or a missing directory
# means the request proceeds and the failure is surfaced once (one warning, one
# counter), because an audit trail that fails closed turns a full disk into a
# bot that cannot fetch anything.
_LOG_PATH = ""
_LOG_MAX_BYTES = 1 << 20          # 1 MiB per file
_LOG_KEEP = 3                     # egress.jsonl, .1, .2 - the .3 is deleted
_LOG_BROKEN = False
_LOG_WARNED = False


def configure_log(data_dir: str) -> None:
    """Point the durable record at <data_dir>/egress.jsonl (boot, or a test)."""
    global _LOG_PATH, _LOG_BROKEN, _LOG_WARNED
    d = str(data_dir or "").strip()
    _LOG_PATH = os.path.join(d, "egress.jsonl") if d else ""
    _LOG_BROKEN = False
    _LOG_WARNED = False


def log_path() -> str:
    """Where the durable record is, or '' when none is configured."""
    return _LOG_PATH


def _rotate(path: str) -> None:
    """Shift the numbered files and delete the oldest, zeroclaw's rotation."""
    oldest = f"{path}.{_LOG_KEEP - 1}"
    if os.path.exists(oldest):
        os.unlink(oldest)
    for i in range(_LOG_KEEP - 2, 0, -1):
        src = f"{path}.{i}"
        if os.path.exists(src):
            os.replace(src, f"{path}.{i + 1}")
    os.replace(path, f"{path}.1")


def _append_line(entry: dict) -> None:
    """One JSON line, created 0600, appended whole. Never raises."""
    global _LOG_BROKEN, _LOG_WARNED
    if not _LOG_PATH or _LOG_BROKEN:
        return
    import json as _json
    import logging
    import time as _time
    # THE DUMPS IS INSIDE THE PROMISE (issue #182): it sat outside the try, so a
    # value json cannot serialise raised TypeError straight through "never
    # raises" - and record() calls this before the connect, so one exotic value
    # in a `why` broke the very request this function exists to survive.
    try:
        line = _json.dumps(dict(entry, ts=int(_time.time())),
                           separators=(",", ":"), ensure_ascii=False) + "\n"
        data = line.encode("utf-8")
    except (TypeError, ValueError):
        # The fields that identify the call are strings; the part that will not
        # encode is dropped and the line says so, so the record still exists.
        _STATS["log_unserialisable"] = _STATS.get("log_unserialisable", 0) + 1
        try:
            safe = {k: v for k, v in entry.items()
                    if isinstance(v, (str, int, float, bool)) or v is None}
            safe["ts"] = int(_time.time())
            safe["unserialisable"] = True
            line = _json.dumps(safe, separators=(",", ":"),
                               ensure_ascii=False) + "\n"
            data = line.encode("utf-8")
        except (TypeError, ValueError):
            return
    try:
        parent = os.path.dirname(_LOG_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fresh = not os.path.exists(_LOG_PATH)
        if not fresh and os.path.getsize(_LOG_PATH) + len(data) > _LOG_MAX_BYTES:
            _rotate(_LOG_PATH)
            fresh = True
        fd = os.open(_LOG_PATH,
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        if fresh:
            # the mode argument only applies at creation; a file that was
            # already there keeps its bits, so say so rather than widen them
            os.chmod(_LOG_PATH, 0o600)
    except OSError as e:
        _LOG_BROKEN = True
        _STATS["log_failures"] = _STATS.get("log_failures", 0) + 1
        if not _LOG_WARNED:
            _LOG_WARNED = True
            logging.getLogger(__name__).warning(
                "the egress record cannot be written (%s); the calls still "
                "run, and the record is the in-memory list only", e)


def record(method: str, url: str, verdict: str, why: str = "",
           hop: int = 0) -> dict:
    """One line of the egress record: what was asked for, what happened."""
    entry = {"method": (method or "GET").upper(), "url": _plain_url(url),
             "host": netpolicy.host_of(url), "verdict": verdict, "why": why,
             "hop": int(hop)}
    _RECORDS.append(entry)
    if len(_RECORDS) > _MAX_RECORDS:
        del _RECORDS[:len(_RECORDS) - _MAX_RECORDS]
    # BEFORE THE CONNECT: guarded_get records "allowed" and then connects, so a
    # crash mid-fetch still leaves the attempt on disk (nullclaw's ordering)
    _append_line(entry)
    if verdict == "refused":
        _STATS["refused"] += 1
    return entry


def records() -> list:
    return list(_RECORDS)


def stats() -> dict:
    return dict(_STATS)


def reset() -> None:
    """For tests: forget the in-memory record and the counters.

    THE FILE IS NOT TOUCHED: that is the point of it. A test that wants a
    clean file calls configure_log() at a fresh directory."""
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
                      headers=None, max_hops: int = 5,
                      max_bytes: int | None = None):
    """GET, checking the URL and EVERY redirect hop before it is fetched.

    Raises EgressRefused with a plain line instead of connecting. Returns the
    final response; its body is the caller's business, never the record's.

    `max_bytes` caps the body WHILE IT IS READ, not after: a caller that
    checks the length of a response has already paid the memory for it, which
    on a one-core box is the spike the cap exists to prevent. Over the cap is
    a refusal with a plain reason, never a truncated body.
    """
    import httpx
    hop, seen = 0, set()
    target = url
    while True:
        # THE ADDRESS THE CHECK JUDGED IS THE ADDRESS THE SOCKET GOES TO
        # (12-17): one resolution, its answers judged, and the same answers
        # pinned into the transport below. In a thread, because a blocking
        # getaddrinfo on the loop freezes every other turn on the box.
        why, host, declared, answers = await asyncio.to_thread(
            check_addresses, target, allowed)
        if why:
            raise _refuse(target, why, hop=hop)
        record("GET", target, "allowed", hop=hop)
        if target in seen:
            raise EgressRefused(
                f"I stopped following redirects: {netpolicy.host_of(target)} "
                "sent me back to a page I had already checked.", "loop")
        seen.add(target)
        pin = _pin_list(answers)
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
            if max_bytes:
                async with c.stream("GET", target) as s:
                    buf = bytearray()
                    async for chunk in s.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            record("GET", target, "refused",
                                   "body over the size cap", hop=hop)
                            raise _refuse(
                                target,
                                f"the body is larger than {max_bytes} bytes",
                                hop=hop)
                    r = httpx.Response(s.status_code, headers=s.headers,
                                       content=bytes(buf), request=s.request)
            else:
                r = await c.get(target)
            # THE BELT (12-17): the pin is the version-sensitive part, so the
            # name is resolved once more after the response and a different
            # answer is a refusal, not a page.
            again, _ = await asyncio.to_thread(
                resolve_addresses, host, declared)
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
