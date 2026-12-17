"""Import a skill from an https URL as a DRAFT the owner must approve.

Safety, in order: https only on port 443, no userinfo, no private, loopback,
link-local or reserved addresses (every resolved address is checked and the
connection goes to the checked address, so DNS cannot swap it afterwards),
redirects are followed by hand and every hop is checked again, the download
stops at MAX_BYTES, the text must be a valid SKILL.md, and the same secret
and prompt-injection checks as every other skill write apply. Nothing here
runs the skill; the draft sits in data/skills/drafts until approved."""

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from . import curator
from . import skilllint, netpolicy
from .tools import parse_skill

MAX_BYTES = 20_000
MAX_REDIRECTS = 3
TIMEOUT = 15.0
TOTAL_TIMEOUT = 30.0        # whole import: every hop and address
_TEXT_TYPES = ("text/plain", "text/markdown", "text/x-markdown",
               "application/octet-stream", "application/markdown", "")


class ImportError_(curator.CuratorError):
    pass


class _ConnectFail(Exception):
    """Could not connect to this address; the next checked one may work."""


def _bad(msg: str, status: int = 400):
    return curator.CuratorError(status, msg)


def _public(ip_text: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return _public_ip(ip)


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_6TO4 = ipaddress.ip_network("2002::/16")


def _embedded_v4(ip):
    """The IPv4 address hidden inside an IPv6 one: IPv4-mapped, NAT64
    (64:ff9b::/96), 6to4 (2002::/16) and Teredo, or None."""
    if ip.version != 6:
        return None
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _6TO4:
        return ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    if ip.teredo:
        return ip.teredo[1]
    return None


def _public_ip(ip) -> bool:
    inner = _embedded_v4(ip)
    if inner is not None:
        return _public_ip(inner)
    if ip.version == 6 and (ip in _NAT64 or ip in _6TO4):
        return False
    return ip.is_global and not ip.is_multicast


def check_url(url: str):
    """-> (host, path_and_query). Raises CuratorError(400) on anything but
    a plain https URL to a named or public host."""
    try:
        u = urlsplit((url or "").strip())
        port = u.port
    except ValueError:
        raise _bad("bad url")
    if u.scheme != "https":
        raise _bad("only https urls can be imported")
    if not u.hostname or u.username or u.password:
        raise _bad("bad url")
    if port not in (None, 443):
        raise _bad("only the default https port is allowed")
    host = u.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local",
                                             ".internal", ".lan", ".home")):
        raise _bad("local addresses are blocked")
    why = netpolicy.blocked(u.geturl())
    if why:
        raise _bad(f"blocked by the domain policy: {why}")
    if host in ("github.com", "www.github.com") and (
            "/blob/" in u.path or "/tree/" in u.path):
        raise _bad("that is a GitHub page, not the file: use the raw URL "
                   "(raw.githubusercontent.com/...)")
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    return host, path


async def resolve_public(host: str) -> list:
    """Resolve once; return the addresses (IPv4 first) only if EVERY one is
    public. The caller tries them in order."""
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        try:
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except OSError:
            raise _bad("could not resolve that host", 502)
        ips = [i[4][0] for i in infos]
    if not ips or not all(_public(i) for i in ips):
        raise _bad("that address is not public")
    return sorted(dict.fromkeys(ips), key=lambda x: ":" in x)


async def _send(ip: str, host: str, path: str):
    """GET https://host/path through the checked address. Returns
    (status, location, content_type, body). Stops reading at the cap."""
    lit = f"[{ip}]" if ":" in ip else ip
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT,
                                     follow_redirects=False) as c:
            async with c.stream(
                    "GET", f"https://{lit}{path}",
                    headers={"Host": host, "Accept": "text/plain, text/markdown, */*;q=0.1",
                             "User-Agent": "SolusSkillImport/1"},
                    extensions={"sni_hostname": host}) as r:
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise _bad(f"file is over {MAX_BYTES // 1000} KB")
                ctype = r.headers.get("content-type", "").split(";")[0] \
                    .strip().lower()
                return r.status_code, r.headers.get("location", ""), ctype, body
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise _ConnectFail()
    except httpx.TimeoutException:
        raise _bad("the host timed out", 502)
    except httpx.HTTPError as e:
        raise _bad(f"could not fetch it ({type(e).__name__})", 502)


def decode_text(raw: bytes) -> str:
    """The text of a fetched file, with the checks that make it one: UTF-8 (a
    BOM is dropped) and not a web page dressed as a skill."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _bad("that is not a text file")
    head = text.lstrip()[:200].lower()
    if head.startswith(("<!doctype", "<html")):
        raise _bad("that is a web page, not a skill file")
    return text


async def fetch_bytes(url: str, resolve=resolve_public, send=_send,
                      types=None) -> bytes:
    """The BYTES at url, through the same checks fetch_text applies.

    Separate from fetch_text because a hub index names a sha256 of the bytes
    (NullClaw's verifyWebSkillDigest, src/skills.zig, read 12-17), and hashing
    re-encoded text is not the same file: a CRLF line ending or a BOM changes
    the bytes and not the text.
    """
    cur = url
    for _hop in range(MAX_REDIRECTS + 1):
        host, path = check_url(cur)
        ips = await resolve(host)
        if isinstance(ips, str):
            ips = [ips]
        for ip in ips:
            try:
                status, loc, ctype, body = await send(ip, host, path)
                break
            except _ConnectFail:
                continue
        else:
            raise _bad("could not connect to that host", 502)
        if status in (301, 302, 303, 307, 308) and loc:
            cur = urljoin(f"https://{host}{path}", loc)
            continue
        if status != 200:
            raise _bad(f"the host answered {status}", 502)
        if ctype not in (types or _TEXT_TYPES):
            raise _bad("that is not a text file")
        return body
    raise _bad("too many redirects")


async def fetch_text(url: str, resolve=resolve_public, send=_send) -> str:
    """The text at url. The checks live in fetch_bytes and decode_text."""
    return decode_text(await fetch_bytes(url, resolve, send))


def _validate(text: str, name: str = ""):
    """The one import pipeline: frontmatter, size and secret checks,
    injection screen. Returns (name, description, body, foreign tags)."""
    text = text.lstrip("\ufeff")
    if not text.startswith("---"):
        raise _bad("not a skill file: it needs name and description "
                   "frontmatter")
    meta, body, err = parse_skill(text, "")
    if err:
        raise _bad("not a valid skill file: " + err)
    sname = (name or meta.get("name", "")).strip().lower().replace("_", "-")
    desc = curator._clean_desc(meta.get("description", ""))
    curator._check(sname, desc, body)           # size and secret checks
    # THE LINTER, BEFORE ANY PACK IS LOADABLE (main 12-17): a guide can talk
    # the agent into piping a download into a shell or wiping a root, and the
    # text reads like instructions rather than code, so nothing else looks.
    _bad_lint = skilllint.why_broken(sname, desc, body)
    if _bad_lint:
        raise _bad(_bad_lint)
    why = curator.injection_reason(sname + "\n" + desc + "\n" + body)
    if why:
        raise _bad("refused: the text looks like it tries to instruct the "
                   f"agent ({why})")
    return sname, desc, body, meta.get("tag_list", [])


def _existing_bodies(data_dir: str) -> list:
    """[(name, body), ...] over every pack the agent can load: the bundled
    skills, the approved ones and the drafts. Dedupe is across packs because
    the same guide in two of them is the case that rots."""
    out = []
    bundled = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "skills")
    for d in (curator.approved_dir(data_dir), curator.drafts_dir(data_dir),
              bundled):
        if not os.path.isdir(d):
            continue
        for name in curator._names(d):
            sk = curator._read(d, name)
            if sk:
                out.append((name, sk.get("body") or ""))
        for name in sorted(os.listdir(d)):            # name/SKILL.md packs
            p = os.path.join(d, name, "SKILL.md")
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        _m, _b, _e = parse_skill(f.read(), name)
                except OSError:
                    continue
                if not _e:
                    out.append((name, _b))
    return out


def _tags(foreign: list) -> str:
    keep = [t for t in foreign if t not in ("imported", "draft", "curated")]
    return "[" + ", ".join(keep[:8] + ["imported", "draft"]) + "]"


async def _fetch(url, resolve, send) -> str:
    try:
        return await asyncio.wait_for(fetch_text(url, resolve, send),
                                      TOTAL_TIMEOUT)
    except asyncio.TimeoutError:
        raise _bad("the import took longer than 30 seconds", 502)


async def import_skill(data_dir: str, url: str, name: str = "",
                       resolve=resolve_public, send=_send) -> dict:
    """Fetch, validate, and save a draft. Returns the draft's summary."""
    text = await _fetch(url, resolve, send)
    sname, desc, body, foreign = _validate(text, name)
    host, path = check_url(url)
    origin = f"{host}{urlsplit(url).path}"[:200]
    return save_draft(data_dir, sname, desc, body, foreign, origin)


def save_draft(data_dir: str, sname: str, desc: str, body: str,
               foreign: list, origin: str) -> dict:
    """The one write an import or a hub install performs: a DRAFT under the
    curator's lock, refused when the name is taken, when the drafts are full,
    or when the same guide is already here under another name.

    THE ONE WRITE PATH (12-17): the hub calls this too, so a pack that arrives
    from a catalogue goes through exactly the checks and the same lock as one
    that arrives from a URL - the only difference is where the URL came from.
    """
    dd = curator.drafts_dir(data_dir)
    # the checks and the write are one hold: two imports of the same pack
    # both passed the checks before either wrote, and the loser still said
    # "draft ready" for a file the winner had replaced
    with curator.writing(data_dir, f"the skill {sname}"):
        if (curator._locate(data_dir, sname)
                or sname in curator._bundled_names()):
            raise _bad("a skill with that name already exists", 409)
        if len(curator._names(dd)) >= curator.MAX_DRAFTS:
            raise _bad("too many drafts; delete or approve some first", 409)
        _twin = skilllint.duplicate_of(body, _existing_bodies(data_dir))
        if _twin:
            raise _bad("that guide is already here as " + _twin, 409)
        curator._write(f"{dd}/{sname}.md", sname, desc, _tags(foreign),
                       "import", body, origin=origin)
    return {"name": sname, "state": "draft", "origin": origin}


async def update_skill(data_dir: str, name: str, resolve=resolve_public,
                       send=_send) -> dict:
    """Re-run the exact import pipeline against the skill's recorded origin.
    The new version lands as a DRAFT that replaces the approved skill only
    when the owner approves it; an approved skill is never auto-replaced."""
    sk = curator.get(data_dir, name)
    if not sk or sk.get("state") not in ("approved", "draft") \
            or sk.get("source") != "import" or not sk.get("origin"):
        raise _bad("that skill was not imported from a URL, so there is "
                   "nothing to update from", 404)
    # the origin was stored as host/path; it is re-checked like a new URL
    url = "https://" + sk["origin"]
    text = await _fetch(url, resolve, send)
    sname, desc, body, foreign = _validate(text)
    if sname != name:
        raise _bad(f"the file now names itself {sname}; not updating "
                   f"{name} from it", 409)
    if sk["state"] == "approved" and desc == sk["description"] \
            and body.strip() == sk["body"].strip():
        return {"name": name, "state": "approved", "changed": False,
                "origin": sk["origin"]}
    dd = curator.drafts_dir(data_dir)
    with curator.writing(data_dir, f"the skill {name}"):
        if sk["state"] == "approved":
            curator._write(f"{dd}/{name}.md", name, desc, _tags(foreign),
                           "import", body, origin=sk["origin"],
                           update_of=name)
            return {"name": name, "state": "draft", "changed": True,
                    "update_of": name, "origin": sk["origin"]}
        curator._write(f"{dd}/{name}.md", name, desc, _tags(foreign), "import",
                       body, origin=sk["origin"])
    return {"name": name, "state": "draft", "changed": True,
            "origin": sk["origin"]}
