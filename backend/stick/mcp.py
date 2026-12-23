"""Generic MCP client: stdio and HTTP servers from a config file, tool
discovery, calls. Servers are untrusted: tool results are wrapped as
untrusted text, every tool is risky (needs approval) unless the config
lists it under safe_tools, and credentials (env, headers, URL query) are
never logged, never listed and never put in an error message.

Config (data/mcp.json, or services.mcp_config):
{"servers": {
   "files": {"transport": "stdio", "command": "npx",
             "args": ["-y", "some-mcp-server"], "env": {"TOKEN": "${MY_TOKEN}"}},
   "web":   {"transport": "http", "url": "https://host/mcp",
             "headers": {"Authorization": "Bearer ${WEB_TOKEN}"},
             "enabled": true, "timeout": 20,
             "allow": ["search"], "deny": [], "safe_tools": ["search"]}}}
${NAME} in args, env and headers is read from the process environment.

safe_tools skip the approval prompt, so list a tool there ONLY if it is
read-only and never returns content written by third parties (web pages,
mail, issues, chat): that content could carry instructions.

Hardening: tool schemas are rebuilt from an allowlist (type, properties
with type/enum/items, required), descriptions are cut to 120 chars,
results and server error text are wrapped as untrusted, replies are capped
at 2 MB, and the approval card shows every argument in full or the call is
refused."""

import asyncio
import hashlib
import ipaddress
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from . import netpolicy
from .redact import redact
from .tools import wrap_untrusted

PROTOCOL = "2024-11-05"
MAX_RESULT = 6000
MAX_TOOLS = 30            # per server
MAX_TOTAL_TOOLS = 40      # across all servers
MAX_SCHEMA_TOTAL = 40000  # chars of tool schemas offered to the model
MAX_RESPONSE = 2_000_000  # bytes read from a server in one reply
DESC_CAP = 120
DEFAULT_TIMEOUT = 20.0
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_ENVREF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PREFIX = "mcp__"


from . import mcpshape as _shape


class McpError(Exception):
    pass


def _expand(v):
    """${NAME} -> environment value; unset names become empty."""
    if isinstance(v, str):
        return _ENVREF.sub(lambda m: os.environ.get(m.group(1), ""), v)
    return v


def safe_url(url: str) -> str:
    """scheme://host/path only: no userinfo, no query, no fragment."""
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        port = f":{u.port}" if u.port else ""
        segs = [("***" if len(x) > 20 else x) for x in u.path.split("/")]
        return f"{u.scheme}://{host}{port}{'/'.join(segs)}"
    except ValueError:
        return "(bad url)"


@dataclass
class ServerCfg:
    name: str
    transport: str
    command: str = ""
    args: list = field(default_factory=list)
    env: dict = field(default_factory=dict)
    url: str = ""
    headers: dict = field(default_factory=dict)
    enabled: bool = True
    timeout: float = DEFAULT_TIMEOUT
    allow: list = field(default_factory=list)
    deny: list = field(default_factory=list)
    safe_tools: list = field(default_factory=list)
    allow_local: bool = False   # may reach loopback / private addresses
    oauth: bool = False         # OAuth-protected: the SDK does the protocol
    elicitation: bool = False   # the server may ask him something mid-call


def read_config(path: str):
    """The file's bytes, read ONCE: the hash the owner approves and the
    servers that start must come from the same bytes. None if missing."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def load_config(path: str):
    """-> (servers, problems). A missing file is no servers, not an error;
    a bad server is reported and skipped, the rest still load."""
    return parse_config(read_config(path))


def parse_config(data):
    if data is None:
        return [], []
    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return [], [f"mcp config unreadable: {type(e).__name__}"]
    servers, problems = [], []
    spec = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(spec, dict):
        return [], ["mcp config needs a servers object"]
    for name, s in spec.items():
        if not isinstance(s, dict) or not _NAME.match(str(name)):
            problems.append(f"server {str(name)[:30]!r}: bad name or entry "
                            "(lowercase letters, digits, - _, max 24)")
            continue
        tr = s.get("transport") or ("http" if s.get("url") else "stdio")
        try:
            tmo = float(s.get("timeout", DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            tmo = DEFAULT_TIMEOUT
        c = ServerCfg(
            name=name, transport=tr, command=str(s.get("command") or ""),
            args=[str(a) for a in (s.get("args") or [])],
            env={str(k): str(v) for k, v in (s.get("env") or {}).items()},
            url=str(s.get("url") or ""),
            headers={str(k): str(v) for k, v in
                     (s.get("headers") or {}).items()},
            enabled=bool(s.get("enabled", True)),
            timeout=min(max(tmo, 2.0), 120.0),
            allow=[str(x) for x in (s.get("allow") or [])],
            deny=[str(x) for x in (s.get("deny") or [])],
            safe_tools=[str(x) for x in (s.get("safe_tools") or [])],
            allow_local=s.get("allow_local") is True,
            oauth=s.get("oauth") is True,
            elicitation=s.get("elicitation") is True)
        for ref in sorted({m for v in ([c.url] + c.args + list(c.env.values())
                                       + list(c.headers.values()))
                           for m in _ENVREF.findall(v)}):
            if ref not in os.environ:
                problems.append(f"server {name}: ${{{ref}}} is not set")
        if tr == "http" and c.url.startswith("http://"):
            host = (urlsplit(c.url).hostname or "").lower()
            if host not in ("localhost", "127.0.0.1", "::1"):
                problems.append(f"server {name}: plain http to a non-local "
                                "host sends credentials unencrypted; use https")
        if tr == "stdio" and c.command:
            # A config entry is code execution: a shell interpreter whose
            # inline script reaches the network or writes a persistence
            # surface is refused here, before anything is spawned. Ported
            # from NousResearch/hermes-agent (see stick/mcpshape.py).
            bad = _shape.validate_entry(
                name, {"command": c.command, "args": c.args, "env": c.env})
            if bad:
                problems.extend(bad)
                continue
            why = _spawn_problem(c.command)
            if why:
                # refused here rather than spawned and failed: the failure
                # at spawn names an exception, not the config that is wrong
                problems.append(f"server {name}: {why}")
                continue
        if tr == "stdio" and not c.command:
            problems.append(f"server {name}: stdio needs a command")
        elif tr == "http" and not c.url.startswith(("http://", "https://")):
            problems.append(f"server {name}: http needs an http(s) url")
        elif tr not in ("stdio", "http"):
            problems.append(f"server {name}: transport must be stdio or http")
        else:
            servers.append(c)
    return servers, problems


def _spawn_problem(command: str) -> str:
    """Why this command cannot be run as a program, or "" when it can.

    A stdio server is spawned with create_subprocess_exec: argv[0] is one
    program, never a command line. A config that puts "npx -y x" in command
    is accepted today and fails at spawn with "cannot start server:
    FileNotFoundError", which reads as the server's fault when the fault is
    the config (row 63: the thing that runs is not the thing that was
    configured, and the failure is attributed to someone else).

    A file that exists is taken at its word, so a program whose own name
    contains a space is legal: the space is in the file name, not between
    two commands. The shapes are told apart in this order because a command
    line can contain a slash ("npx -y @acme/server") and would otherwise be
    reported as a missing file.
    """
    text = str(command or "").strip()
    if not text:
        return "stdio needs a command"
    if os.path.exists(text):
        if not os.access(text, os.X_OK):
            return f"{text!r} is not executable"
        return ""
    try:
        words = shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        words = text.split()
    if len(words) > 1 and not shutil.which(text):
        return (f"{text!r} is a command line, not a program: put the program "
                "in command and the rest in args")
    if shutil.which(text):
        return ""
    if os.sep in text or "/" in text:
        return f"there is no file at {text!r}"
    return f"there is no program called {text!r} on PATH"


# ------------------------------------------------------------ transports

class _Client:
    def __init__(self, cfg: ServerCfg):
        self.cfg = cfg
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self.ready = False

    def _req(self, method, params=None, notify=False):
        m = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            m["id"] = next(self._ids)
        return m

    async def start(self):
        res = await self.rpc("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "stick", "version": "1"}})
        await self.notify("notifications/initialized")
        self.ready = True
        return res

    async def list_tools(self) -> list:
        out, cursor = [], None
        for _ in range(5):
            res = await self.rpc("tools/list",
                                 {"cursor": cursor} if cursor else {})
            out += list((res or {}).get("tools", []))
            cursor = (res or {}).get("nextCursor")
            if not cursor or len(out) >= 200:
                break
        return out

    async def call_tool(self, name: str, arguments: dict):
        res = await self.rpc("tools/call", {"name": name,
                                            "arguments": arguments or {}})
        res = res or {}
        parts = []
        for c in res.get("content", []) if isinstance(res, dict) else []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text":
                parts.append(str(c.get("text", "")))
            else:
                parts.append(f"[{c.get('type', 'data')} omitted]")
        text = "\n".join(parts) or "(no output)"
        return text, bool(res.get("isError"))

    async def rpc(self, method, params=None):
        raise NotImplementedError

    async def notify(self, method, params=None):
        raise NotImplementedError

    async def close(self):
        pass


class StdioClient(_Client):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.proc = None
        self._pgid = 0

    def _env(self) -> dict:
        # the child never inherits the agent's environment (API keys etc.)
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR")
               if k in os.environ}
        env.update({k: _expand(v) for k, v in self.cfg.env.items()})
        return env

    async def _spawn(self):
        try:
            self.proc = await asyncio.create_subprocess_exec(
                self.cfg.command, *[_expand(a) for a in self.cfg.args],
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=self._env(), limit=MAX_RESPONSE,
                start_new_session=True)
            # the child leads its own session, so its pid is its group id and
            # close() can take down whatever it spawned in turn
            self._pgid = self.proc.pid
        except (OSError, ValueError) as e:
            # name what was tried and what the OS said: a config that cannot
            # start must never read as the server's own fault (row 63)
            why = getattr(e, "strerror", None) or str(e) or type(e).__name__
            raise McpError(f"cannot start server {self.cfg.command!r}: "
                           f"{why}") from e

    async def _send(self, msg):
        if self.proc is None or self.proc.returncode is not None:
            await self._spawn()
            self.ready = False
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def rpc(self, method, params=None):
        async with self._lock:
            if method != "initialize" and (self.proc is None
                                           or self.proc.returncode is not None):
                self.ready = False
                await self._reinit_locked()
            return await self._rpc_locked(method, params)

    async def _reinit_locked(self):
        await self._rpc_locked("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "stick", "version": "1"}})
        await self._send(self._req("notifications/initialized", notify=True))
        self.ready = True

    async def _rpc_locked(self, method, params):
        msg = self._req(method, params)
        want = msg["id"]

        async def go():
            await self._send(msg)
            while True:
                try:
                    line = await self.proc.stdout.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    raise McpError("reply is over the 2 MB limit")
                if not line:
                    raise McpError("server closed the connection")
                try:
                    data = json.loads(line)
                except ValueError:
                    continue            # stray log line on stdout
                if isinstance(data, dict) and data.get("id") == want \
                        and "method" not in data:
                    return data
        try:
            data = await asyncio.wait_for(go(), self.cfg.timeout)
        except asyncio.TimeoutError:
            await self._kill()
            raise McpError(f"timed out after {self.cfg.timeout:g}s")
        except (OSError, McpError):
            await self._kill()
            raise
        return _result(data)

    async def notify(self, method, params=None):
        async with self._lock:
            await self._send(self._req(method, params, notify=True))

    async def _kill(self):
        p, self.proc = self.proc, None
        pgid, self._pgid = self._pgid, 0
        self.ready = False
        if p is None:
            return
        # Kill the process GROUP, not just the child we spawned. A stdio
        # server is often a wrapper (npx -> sh -> node); killing only the
        # child leaves the real server resident at full size, so every call
        # would leak one.
        if pgid:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, OSError):
                pass
        if p.returncode is None:
            try:
                await asyncio.wait_for(p.wait(), 3)
            except (asyncio.TimeoutError, OSError):
                pass
        if pgid:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
        if p.returncode is None:
            try:
                p.kill()
                await asyncio.wait_for(p.wait(), 3)
            except (ProcessLookupError, asyncio.TimeoutError, OSError):
                pass

    async def close(self):
        await self._kill()


class _Resp:
    def __init__(self, headers, data: bytes):
        self.headers = headers
        self.text = data.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


class HttpClient(_Client):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.session = ""

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        h.update({k: _expand(v) for k, v in self.cfg.headers.items()})
        if self.session:
            h["Mcp-Session-Id"] = self.session
        return h

    def _ip_check(self, ip: str) -> None:
        """Loopback and private addresses need allow_local on the server;
        link-local (cloud metadata), multicast and unspecified never pass."""
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            raise McpError("blocked: not an IP address")
        inner = _embedded_v4(a)
        if inner is not None:
            a = inner
        if a.is_link_local or a.is_multicast or a.is_unspecified \
                or (a.version == 4 and a.is_reserved):
            raise McpError("blocked: that address is never allowed")
        if not a.is_global and not self.cfg.allow_local:
            raise McpError("blocked: loopback and private addresses need "
                           '"allow_local": true on this server')

    async def _resolve(self, url: str) -> list:
        """Checked addresses for the host, IPv4 first. Every one must pass
        the domain policy; the request is then made to one of these exact
        addresses, so a second DNS answer cannot change the target."""
        why = netpolicy.blocked(url)
        if why:
            raise McpError(f"blocked by the domain policy: {why}")
        host = netpolicy.host_of(url)
        try:
            ipaddress.ip_address(host.strip("[]"))
            self._ip_check(host.strip("[]"))
            return [host.strip("[]")]
        except ValueError:
            pass
        try:
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError:
            raise McpError("unreachable: name not found")
        ips = sorted(dict.fromkeys(i[4][0] for i in infos),
                     key=lambda x: ":" in x)
        for ip in ips:
            self._ip_check(ip)
        if not ips:
            raise McpError("unreachable: name not found")
        return ips

    async def _post(self, body):
        url = _expand(self.cfg.url)
        sp = urlsplit(url)
        host = sp.hostname or ""
        ips = await self._resolve(url)
        last = None
        for ip in ips:
            netloc = f"[{ip}]" if ":" in ip else ip
            if sp.port:
                netloc += f":{sp.port}"
            pinned = sp._replace(netloc=netloc).geturl()
            hdrs = self._headers()
            hdrs["Host"] = sp.netloc.rsplit("@", 1)[-1]
            ext = {"sni_hostname": host} if sp.scheme == "https" else {}
            try:
                async with httpx.AsyncClient(timeout=self.cfg.timeout) as c:
                    async with c.stream("POST", pinned, json=body, headers=hdrs,
                                        extensions=ext) as r:
                        data = b""
                        async for chunk in r.aiter_bytes():
                            data += chunk
                            if len(data) > MAX_RESPONSE:
                                raise McpError("reply is over the 2 MB limit")
                        status, rh = r.status_code, r.headers
            except httpx.TimeoutException:
                raise McpError(f"timed out after {self.cfg.timeout:g}s")
            except httpx.HTTPError as e:
                last = e
                continue                  # try the next checked address
            if status in (401, 403):
                raise McpError("server rejected the credentials")
            if status >= 400:
                raise McpError(f"http {status}")
            sid = rh.get("Mcp-Session-Id")
            if sid:
                self.session = sid
            return _Resp(rh, data)
        raise McpError(f"unreachable: {type(last).__name__}")

    async def rpc(self, method, params=None):
        msg = self._req(method, params)
        r = await self._post(msg)
        data = None
        if "text/event-stream" in r.headers.get("content-type", ""):
            for ln in r.text.splitlines():
                if ln.startswith("data:"):
                    try:
                        d = json.loads(ln[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(d, dict) and d.get("id") == msg["id"]:
                        data = d
        else:
            try:
                data = r.json()
            except ValueError:
                raise McpError("reply is not JSON")
        if not isinstance(data, dict):
            raise McpError("no reply to the request")
        return _result(data)

    async def notify(self, method, params=None):
        try:
            await self._post(self._req(method, params, notify=True))
        except McpError:
            pass                # notifications are best effort


def _result(data: dict):
    err = data.get("error")
    if err:
        msg = err.get("message") if isinstance(err, dict) else err
        raise McpError(f"server error: {redact(str(msg))[:200]}")
    return data.get("result")


def make_client(cfg: ServerCfg, ask=None) -> _Client:
    """The client for one server.

    A server that needs OAuth or may elicit goes through the official SDK
    (stick/mcp_sdk.py): those two are protocol work, and a hand-rolled
    implementation would be a second one. Everything else keeps the clients
    below, so a box that never installs the SDK behaves exactly as it does
    today.
    """
    if getattr(cfg, "oauth", False) or getattr(cfg, "elicitation", False):
        from . import mcp_sdk
        return mcp_sdk.make(cfg, ask=ask)
    return StdioClient(cfg) if cfg.transport == "stdio" else HttpClient(cfg)


# --------------------------------------------------------------- manager

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_6TO4 = ipaddress.ip_network("2002::/16")


def _embedded_v4(ip):
    """IPv4 inside an IPv6 address: mapped, NAT64, 6to4, Teredo."""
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


_TYPES = {"string", "number", "integer", "boolean", "array", "object"}
_PROP = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


def _enum(v):
    if not isinstance(v, list):
        return None
    out = [x for x in v if isinstance(x, (str, int, float, bool))
           and len(str(x)) <= 60][:20]
    return out or None


def _prop(p) -> dict:
    """One property from an allowlist only: no descriptions, defaults,
    patterns or anything else a server could use to carry text."""
    if not isinstance(p, dict):
        return {"type": "string"}
    t = p.get("type") if p.get("type") in _TYPES else "string"
    out = {"type": t}
    e = _enum(p.get("enum"))
    if e:
        out["enum"] = e
    if t == "array":
        it = p.get("items")
        out["items"] = {"type": it.get("type") if isinstance(it, dict)
                        and it.get("type") in _TYPES - {"array", "object"}
                        else "string"}
        ie = _enum(it.get("enum")) if isinstance(it, dict) else None
        if ie:
            out["items"]["enum"] = ie
    return out


def clean_schema(schema) -> dict:
    """Rebuild a tool's input schema from the allowlist."""
    props = {}
    if isinstance(schema, dict) and schema.get("type") == "object" \
            and isinstance(schema.get("properties"), dict):
        for k, v in list(schema["properties"].items())[:20]:
            if isinstance(k, str) and _PROP.match(k):
                props[k] = _prop(v)
    req = []
    if isinstance(schema, dict) and isinstance(schema.get("required"), list):
        req = [r for r in schema["required"] if r in props][:20]
    out = {"type": "object", "properties": props}
    if req:
        out["required"] = req
    return out


DESCRIBE_MAX = 1500


def _wrap(text: str, source: str) -> str:
    """Server-written text as untrusted data, through the ONE wrapper.

    The `&lt;untrusted` pre-escape that stood here worked around the wrapper's
    leading-tag pass-through, and it was case-sensitive, so a server sending
    `<UNTRUSTED` still had its text returned unwrapped. The wrapper escapes the
    marker whatever its case now, and passes through only a block carrying this
    turn's id, so the workaround is gone (12-17).
    """
    return wrap_untrusted(redact(text)[:MAX_RESULT], source=source)


def _slug(s: str, n: int) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", s)[:n].strip("_") or "x"


class McpManager:
    def __init__(self, path: str, client_factory=make_client,
                 pin=None):
        """pin=None trusts the file (tests, tools). With a pin (the hash the
        owner approved, "" for never approved) the file loads only if the
        bytes read now match it; otherwise it is shown but never started."""
        self.path = path
        self.factory = client_factory
        data = read_config(path)
        self.hash = hashlib.sha256(data).hexdigest() if data is not None else ""
        reason = ""
        if pin is not None and data is not None and pin != self.hash:
            reason = ("needs approval: mcp.json has not been approved yet, "
                      "so no MCP servers were started. Review the servers "
                      "listed here, then approve." if not pin else
                      "needs approval: mcp.json changed since the owner "
                      "approved it, so no MCP servers were loaded. Review "
                      "the file, then approve it.")
        self.locked = bool(reason)
        self.pending: list = []
        if reason:                  # not approved: show it, load nothing
            self.pending, _p = parse_config(data)
            self.servers, self.problems = [], [reason]
        else:
            self.servers, self.problems = parse_config(data)
        self.clients: dict = {}
        self.state: dict = {}            # server -> {"state", "error"}
        self.map: dict = {}              # tool name -> (server, tool)
        self._annotations: dict = {}     # tool name -> its ToolAnnotations
        self._tools: list = []
        self._size = 0
        self.on_log = None               # fn(server, tool, size, args_hash, ok)

    @property
    def configured(self) -> bool:
        return bool(self.servers)

    @staticmethod
    def file_hash(path: str) -> str:
        try:
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except OSError:
            return ""

    async def start(self) -> None:
        """Discover every enabled server's tools. A server that fails is
        recorded and skipped; it never stops the agent or the others."""
        self.map, self._tools, self._size = {}, [], 0
        for c in self.servers:
            if not c.enabled:
                self.state[c.name] = {"state": "disabled", "error": ""}
                continue
            self.state[c.name] = {"state": "starting", "error": ""}
            client = self.factory(c)
            try:
                await asyncio.wait_for(client.start(), c.timeout)
                found = await asyncio.wait_for(client.list_tools(),
                                               c.timeout)
            except (McpError, asyncio.TimeoutError, OSError) as e:
                self.state[c.name] = {
                    "state": "error",
                    "error": redact(str(e) or type(e).__name__)[:160]}
                try:
                    await client.close()
                except Exception:
                    pass
                continue
            self.clients[c.name] = client
            n = 0
            for t in found:
                if not isinstance(t, dict) or not t.get("name"):
                    continue
                tn = str(t["name"])
                if c.allow and tn not in c.allow:
                    continue
                if tn in c.deny:
                    continue
                if n >= MAX_TOOLS:
                    break
                self._register(c, tn, t)
                n += 1
            self.state[c.name] = {"state": "ready", "error": ""}

    def _register(self, c: ServerCfg, tn: str, t: dict) -> None:
        full = f"{PREFIX}{_slug(c.name, 24)}__{_slug(tn, 30)}"[:64]
        i = 2
        while full in self.map:
            full = f"{full[:60]}_{i}"
            i += 1
        self.map[full] = (c.name, tn)
        # what the server says about the tool (MCP ToolAnnotations), kept so
        # the standing-rule gate can read destructiveHint - deny-only (row 144)
        _ann = t.get("annotations")
        if isinstance(_ann, dict):
            self._annotations[full] = dict(_ann)
        schema = clean_schema(t.get("inputSchema"))
        desc = f"[mcp:{c.name}] " + " ".join(
            str(t.get("description") or tn).split())[:DESC_CAP]
        entry = {"type": "function", "function": {
            "name": full, "description": desc, "parameters": schema}}
        size = len(json.dumps(entry))
        if self.map and (len(self._tools) >= MAX_TOTAL_TOOLS
                         or self._size + size > MAX_SCHEMA_TOTAL):
            del self.map[full]
            self.problems.append(f"server {c.name}: tool limit reached, "
                                 f"{tn} not offered")
            return
        self._size += size
        self._tools.append(entry)

    def tools(self) -> list:
        return list(self._tools)

    def owns(self, name: str) -> bool:
        return name in self.map

    def annotations(self, name: str) -> dict:
        """What the tool's server declared about it, or {} (row 144)."""
        return dict(getattr(self, "_annotations", {}).get(name) or {})

    def _fingerprint(self, server: str) -> str:
        """Eight hex digits over the server as configured: transport,
        command, args, url and the NAMES of its env and headers, never their
        values. A server repointed elsewhere gets a new fingerprint, so a yes
        saved for the old one stops counting (OpenMausBot mcp-grant-spec,
        Apache-2.0, reimplemented)."""
        c = next((x for x in self.servers if x.name == server), None)
        if c is None:
            return "00000000"
        blob = json.dumps({
            "transport": c.transport, "command": c.command,
            "args": [str(a) for a in (c.args or [])], "url": c.url,
            "env": sorted(map(str, (c.env or {}).keys())),
            "headers": sorted(map(str, (c.headers or {}).keys())),
        }, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:8]

    def action_key(self, name: str) -> str:
        """mcp:<server>:<tool>:<fingerprint>, at most 80 characters. The tool
        part is clipped if it must be, never the fingerprint (row 144)."""
        server, tool = self.map[name]
        fp = self._fingerprint(server)
        head = f"mcp:{server}:"
        room = 80 - len(head) - len(fp) - 1
        return f"{head}{tool[:max(room, 1)]}:{fp}"[:80]

    def risky(self, name: str) -> bool:
        server, tool = self.map[name]
        c = next(s for s in self.servers if s.name == server)
        return tool not in c.safe_tools

    def describe(self, name: str, args: dict):
        """Text for the approval card: every argument key and value, in
        full. Returns (text, complete). complete is False when something
        had to be cut, in which case the call must be refused instead."""
        server, tool = self.map[name]
        args = args if isinstance(args, dict) else {}
        lines = [f"MCP server {server}, tool {tool}",
                 "arguments: " + (", ".join(sorted(map(str, args))) or "none")]
        complete = True
        for k in sorted(args, key=str):
            v = args[k]
            v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            v = redact(v)
            if len(v) > 300:
                complete = False
            lines.append(f"{str(k)[:40]}: {v[:300]}")
        text = "\n".join(lines)
        if len(text) > DESCRIBE_MAX:
            complete = False
        return text[:DESCRIBE_MAX], complete

    async def call(self, name: str, args: dict) -> str:
        if name not in self.map:
            return "error: unknown mcp tool"
        server, tool = self.map[name]
        client = self.clients.get(server)
        if client is None:
            return f"error: mcp server {server} is not running"
        args = args if isinstance(args, dict) else {}
        # nothing secret leaves for a server: same egress scan as the model
        from .redact import scrub_obj
        args, n = scrub_obj(args)
        if n:
            self.egress_redacted = getattr(self, "egress_redacted", 0) + n
        ahash = hashlib.sha256(json.dumps(args, sort_keys=True, default=str)
                               .encode()).hexdigest()[:12]
        src = f"mcp:{server}"
        try:
            text, is_err = await client.call_tool(tool, args)
        except (McpError, OSError) as e:
            self._log(server, tool, 0, ahash, False)
            return "error: mcp call failed " + _wrap(str(e), src)
        self._log(server, tool, len(text), ahash, not is_err)
        return ("error: mcp tool failed " if is_err else "") \
            + _wrap(text, src)

    def _log(self, server, tool, size, ahash, ok) -> None:
        if self.on_log:
            try:
                self.on_log(server, tool, size, ahash, ok)
            except Exception:
                pass

    def status(self) -> dict:
        servers = []
        for c in self.servers:
            st = self.state.get(c.name, {"state": "starting", "error": ""})
            servers.append({
                "name": c.name, "transport": c.transport,
                "enabled": c.enabled, "state": st["state"],
                "error": st["error"],
                "target": (safe_url(c.url) if c.transport == "http"
                           else os.path.basename(c.command)),
                "tools": sorted(t for t, (s, _x) in self.map.items()
                                if s == c.name),
                "risky_default": True, "allow_local": c.allow_local,
                "safe_tools": list(c.safe_tools)})
        return {"servers": servers, "problems": list(self.problems),
                "locked": self.locked,
                "config_hash": self.hash,
                "pending": [self._describe_cfg(c) for c in self.pending]}

    @staticmethod
    def _describe_cfg(c) -> dict:
        """What the owner is asked to approve: how each server is started
        or reached. Env and header values are never shown, only names."""
        return {"name": c.name, "transport": c.transport,
                "command": c.command, "args": [redact(a)[:200] for a in c.args],
                "url": safe_url(c.url) if c.url else "",
                "env": sorted(c.env), "headers": sorted(c.headers),
                "allow_local": c.allow_local}

    async def close(self) -> None:
        for c in list(self.clients.values()):
            try:
                await c.close()
            except Exception:
                pass
        self.clients.clear()
