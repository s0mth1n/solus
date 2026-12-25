"""AI browser: headless Chromium driven over the Chrome DevTools Protocol.

Stdlib asyncio plus httpx only. A tiny RFC 6455 websocket client talks CDP to
Chromium on the phone:

    chromium --headless=new --no-sandbox --remote-debugging-port=9222 \
        --remote-debugging-address=127.0.0.1

Page text is always returned wrapped as untrusted data. Only http(s) URLs to
public hosts are opened, so a page can never steer the browser at the agent's
own loopback services (app server, phone socket, the CDP port itself).

Integration (agent.py owner): one line, ``browser.register(app)``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import signal
import re
import shutil
import struct
import urllib.parse

import httpx

from . import netpolicy, secrets
from .redact import redact as _redact_text
from .redact import register_secret as _register_secret
from .browser_ops import FormOps
from .browser_ax import AxError, AxPage, AxTimeout

DEFAULT_ENDPOINT = "http://127.0.0.1:9222"
MAX_TEXT = 12000
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# measured 12-09 (google-chrome headless, PSS over the process tree,
# one real wikipedia page per context): idle browser with one blank
# page ~230 MB; each extra context ~180 MB (221 MB for the first,
# amortizing to ~130 MB at 10). The host keeps 700 MB for Stick + OS.
_BROWSER_IDLE_MB = 230
_BROWSER_CTX_MB = 180
_HOST_RESERVE_MB = 700
_CONTEXTS_HARD_MAX = 6


def contexts_budget(mem_total_mb: int, knob: int = 0) -> int:
    """How many isolated browser contexts this host can carry. knob > 0
    is an explicit cap; 0 derives it from RAM. 0 means no browser at
    all: on a 512 MB Nano even the idle browser (~230 MB) plus Stick
    does not fit safely, so browser tools decline instead of OOMing
    every job."""
    if knob > 0:
        return min(knob, _CONTEXTS_HARD_MAX)
    budget = mem_total_mb - _HOST_RESERVE_MB
    if budget < _BROWSER_IDLE_MB:
        return 0
    return min(1 + (budget - _BROWSER_IDLE_MB) // _BROWSER_CTX_MB,
               _CONTEXTS_HARD_MAX)


def _mem_total_mb() -> int:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return 2048


# ---------- per-site profiles ----------
# A Chromium profile carries the cookies of everything it has visited, so one
# shared profile means a login made on one site is present on the next site the
# agent opens. The jar is keyed by the site's registrable domain, which comes
# from the public suffix list shipped as data (stick/data/
# vendor/public_suffix_list.dat, MPL 2.0, pulled from
# https://publicsuffix.org/list/public_suffix_list.dat). The list is the only
# thing that makes the keying correct rather than approximately safe: a login
# made on google.com has to be present on accounts.google.com, and two
# customers under co.ke must never share a jar.
_PSL_PATH = os.path.join(os.path.dirname(__file__), "vendor",
                         "public_suffix_list.dat")


# A rule that is syntactically wrong is dropped rather than guessed at, and a
# file that parses to fewer rules than this is refused whole: a truncated list
# would quietly stop recognising suffixes, and the fallback (key the whole
# host) splits rather than merges, which is the safe direction to fail in.
_PSL_MIN_RULES = 1000
_PSL_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _psl_rule(line: str) -> str:
    """One rule from the list, normalised, or "" when the line is not a rule
    we will act on. Only a leading "*." wildcard and a leading "!" exception
    are allowed: a wildcard anywhere else, an empty label, a character outside
    the host alphabet, or a rule of more than eight labels is refused, because
    a malformed entry is a keying rule nobody reviewed."""
    rule = line.strip().lower()
    exc = rule.startswith("!")
    if exc:
        rule = rule[1:]
    labels = rule.split(".")
    if not rule or len(labels) > 8:
        return ""
    for i, lab in enumerate(labels):
        if lab == "*" and i == 0:
            continue
        if not _PSL_LABEL.match(lab):
            return ""
    if labels[-1] == "*" or "*" in labels[1:]:
        return ""
    return ("!" if exc else "") + rule


def _load_public_suffixes(path: str = _PSL_PATH) -> tuple:
    """(rules, exceptions) from the public suffix list, parsed once at import.
    A rule starting with "*." is a wildcard, one starting with "!" is an
    exception. Empty on any read failure or when the file parses to too few
    rules, and the caller then keys the whole host, which splits rather than
    merges: a list that fails to load must cost a split, never a shared jar."""
    rules, exceptions = set(), set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("//"):
                    continue
                rule = _psl_rule(line)
                if not rule:
                    continue
                if rule.startswith("!"):
                    exceptions.add(rule[1:])
                else:
                    rules.add(rule)
    except OSError:
        return frozenset(), frozenset()
    if len(rules) < _PSL_MIN_RULES:
        return frozenset(), frozenset()
    return frozenset(rules), frozenset(exceptions)


_PSL_RULES, _PSL_EXCEPTIONS = _load_public_suffixes()


def _public_suffix(labels: list) -> str:
    """The public suffix for a host's labels, by the list's own algorithm:
    the longest matching rule wins, an exception rule beats every rule, and a
    wildcard rule covers one label under it. "" when no rule matches."""
    for i in range(len(labels)):
        if ".".join(labels[i:]) in _PSL_EXCEPTIONS:
            return ".".join(labels[i + 1:])
    best = 0
    for i in range(len(labels)):
        cand = ".".join(labels[i:])
        if cand in _PSL_RULES:
            best = max(best, len(labels) - i)
        if i and "*." + cand in _PSL_RULES:
            best = max(best, len(labels) - i + 1)
    return ".".join(labels[len(labels) - best:]) if best else ""


def site_key(host: str) -> str:
    """The site a host belongs to, and therefore which cookie jar it gets.

    A host the list covers keys on its registrable domain: accounts.google.com
    and google.com are one site, shop.example.co.ke and blog.other.co.ke are
    two (example.co.ke, other.co.ke). A host the list has never heard of keys
    on the whole host, with only the www label dropped, so an unlisted suffix
    gives every host its own jar. Empty for a host with no site to key on (an
    IP literal, a bare word, or a host that is itself a public suffix)."""
    h = (host or "").strip().lower().rstrip(".")
    if not h or ":" in h:            # an IPv6 literal has no registrable part
        return ""
    labels = [x for x in h.split(".") if x]
    if len(labels) < 2:
        return ""
    if all(c.isdigit() for c in labels[-1]):   # an IPv4 literal
        return ""
    suffix = _public_suffix(labels)
    if suffix:
        n = len(suffix.split("."))
        if len(labels) <= n:         # the host is itself a public suffix
            return ""
        return ".".join(labels[-(n + 1):])
    if labels[0] == "www" and len(labels) > 2:
        labels = labels[1:]
    return ".".join(labels)


def site_profile_dir(profile_root: str, url: str) -> str:
    """The profile directory that belongs to this URL's site, or "" when
    there is no site to key it on. Only the registrable host reaches the
    path: a URL's path and query never do, so a reset token or a session id
    cannot end up in a filename or a log line."""
    if not profile_root:
        return ""
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""
    key = site_key(host)
    return os.path.join(profile_root, key) if key else ""


class BrowserError(Exception):
    pass


# ---------- minimal websocket (RFC 6455) ----------

def encode_frame(payload: bytes, opcode: int = 1, mask: bool = True) -> bytes:
    head = bytes([0x80 | opcode])
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head += bytes([mbit | n])
    elif n < 65536:
        head += bytes([mbit | 126]) + struct.pack(">H", n)
    else:
        head += bytes([mbit | 127]) + struct.pack(">Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    masked = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return head + key + masked


async def read_frame(reader: asyncio.StreamReader, max_size: int = 64 << 20):
    """Return (fin, opcode, payload). Unmasks client frames when present."""
    b1, b2 = await reader.readexactly(2)
    fin, opcode = bool(b1 & 0x80), b1 & 0x0F
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    if n > max_size:
        raise BrowserError("websocket frame too large")
    key = await reader.readexactly(4) if b2 & 0x80 else None
    data = await reader.readexactly(n) if n else b""
    if key:
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return fin, opcode, data


class WebSocket:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self._lock = asyncio.Lock()
        self.closed = False

    @classmethod
    async def connect(cls, url: str, timeout: float = 10):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "ws":
            raise BrowserError("only ws:// CDP endpoints are supported")
        host, port = u.hostname, u.port or 80
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, limit=1 << 26), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        writer.write((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                      "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                      ).encode())
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
        lines = head.decode("latin1").split("\r\n")
        if " 101 " not in lines[0]:
            writer.close()
            raise BrowserError(f"websocket upgrade refused: {lines[0]}")
        hdrs = {k.lower(): v.strip() for k, v in
                (l.split(":", 1) for l in lines[1:] if ":" in l)}
        want = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
        if hdrs.get("sec-websocket-accept") != want:
            writer.close()
            raise BrowserError("bad websocket accept key")
        return cls(reader, writer)

    async def send(self, text: str):
        async with self._lock:
            self.w.write(encode_frame(text.encode(), 1, mask=True))
            await self.w.drain()

    async def recv(self) -> str | None:
        """Next text message, or None when the peer closed."""
        buf, first = b"", None
        while True:
            try:
                fin, op, data = await read_frame(self.r)
            except (asyncio.IncompleteReadError, ConnectionError):
                self.closed = True
                return None
            if op == 8:
                self.closed = True
                return None
            if op == 9:  # ping -> pong
                async with self._lock:
                    self.w.write(encode_frame(data, 10, mask=True))
                continue
            if op == 10:
                continue
            if op in (1, 2):
                first, buf = op, data
            else:  # continuation
                buf += data
            if fin:
                return buf.decode("utf-8", "replace")

    async def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.w.write(encode_frame(b"", 8, mask=True))
                await self.w.drain()
            except Exception:
                pass
        try:
            self.w.close()
        except Exception:
            pass


# ---------- CDP session ----------

class CDP:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._waiters: list[tuple[str, asyncio.Future]] = []
        self.handlers: dict = {}
        self._task = asyncio.ensure_future(self._pump())

    async def _pump(self):
        while True:
            raw = await self.ws.recv()
            if raw is None:
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if "id" in msg:
                fut = self._pending.pop(msg["id"], None)
                if fut and not fut.done():
                    if "error" in msg:
                        fut.set_exception(BrowserError(
                            str(msg["error"].get("message", msg["error"]))))
                    else:
                        fut.set_result(msg.get("result", {}))
            elif "method" in msg:
                h = self.handlers.get(msg["method"])
                if h:
                    try:
                        h(msg.get("params", {}))
                    except Exception:
                        pass
                for item in list(self._waiters):
                    if item[0] == msg["method"] and not item[1].done():
                        item[1].set_result(msg.get("params", {}))
                        self._waiters.remove(item)
        err = BrowserError("browser connection closed")
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()

    async def call(self, method: str, params: dict | None = None,
                   timeout: float = 20) -> dict:
        if self.ws.closed:
            raise BrowserError("browser connection closed")
        self._id += 1
        fut = asyncio.get_event_loop().create_future()
        self._pending[self._id] = fut
        await self.ws.send(json.dumps(
            {"id": self._id, "method": method, "params": params or {}}))
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(self._id, None)
            raise BrowserError(f"{method} timed out")

    def expect(self, method: str) -> asyncio.Future:
        # called from an awaiting coroutine (goto): get_running_loop fails
        # loudly if that ever stops being true, where get_event_loop would
        # quietly hand back a loop nothing is running
        fut = asyncio.get_running_loop().create_future()
        self._waiters.append((method, fut))
        return fut

    async def close(self):
        self._task.cancel()
        await self.ws.close()


# ---------- URL safety ----------

def check_url(url: str) -> str:
    """Allow only http(s) to public hosts. Raises BrowserError otherwise."""
    u = urllib.parse.urlsplit((url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise BrowserError("only http(s) URLs are allowed")
    host = u.hostname.lower().rstrip(".")
    why = netpolicy.blocked(url)
    if why:
        raise BrowserError(why)
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise BrowserError("local addresses are blocked")
    # ONE PREDICATE FOR ADDRESSES, SHARED WITH THE FETCH PATH (12-17). This
    # used to carry its own copy of the rule - literal, getaddrinfo, then four
    # ipaddress flags - and two copies of an address rule is how the browser
    # ended up stricter than the fetch path without anyone deciding that.
    # stick/egress.py owns the rule now; the browser asks for it with no
    # declaration, because a page the model opens never declares anything.
    from . import egress as _egress
    _answers, _why = _egress.resolve_addresses(host, False)
    if _why:
        raise BrowserError("local addresses are blocked: " + _why)
    return u.geturl()


async def acheck_url(url: str) -> str:
    """check_url off the event loop: getaddrinfo is a blocking C call,
    and on a congested box a slow DNS lookup freezes the whole loop
    (dogfood 12-08 loop-freeze hunt)."""
    return await asyncio.to_thread(check_url, url)


# ---------- the browser ----------

_TEXT_JS = "document.body ? document.body.innerText : ''"
_STATE_JS = ("JSON.stringify({u:location.href,t:document.title,"
             "x:document.body?document.body.innerText:''})")
_LINKS_JS = ("JSON.stringify(Array.from(document.querySelectorAll('a[href]'))"
             ".slice(0,60).map(a=>[(a.innerText||'').trim().slice(0,80),a.href]))")


def _js_str(s: str) -> str:
    return json.dumps(s)


#: how long a launched Chromium may take to answer on its debugging port
START_WAIT_S = 45.0


class Browser(FormOps):
    def __init__(self, endpoint: str | None = None, chromium: str | None = None,
                 autolaunch: bool = True, profile_dir: str = "",
                 download_dir: str = "", upload_roots: list | None = None,
                 profile_root: str = ""):
        self.profile_dir = profile_dir
        self._profile_root = profile_root
        self.download_dir = download_dir
        self.upload_roots = list(upload_roots or [])
        self.dialogs: list[str] = []
        self.endpoint = (endpoint or os.environ.get("STICK_CDP", DEFAULT_ENDPOINT)).rstrip("/")
        self.chromium = chromium
        self.autolaunch = autolaunch
        self._proc = None
        self._cdp: CDP | None = None
        self._target_id: str | None = None
        self._lock = asyncio.Lock()
        self._ax: AxPage | None = None

    # -- lifecycle --
    async def _version(self) -> dict:
        async with httpx.AsyncClient(timeout=3) as c:
            r = await c.get(self.endpoint + "/json/version")
            r.raise_for_status()
            return r.json()

    async def _launch(self):
        exe = self.chromium or next(
            (p for p in (shutil.which(n) for n in
                         ("chromium", "chromium-browser", "google-chrome")) if p), None)
        if not exe:
            raise BrowserError("Chromium is not installed or not running on the CDP port")
        port = urllib.parse.urlsplit(self.endpoint).port or 9222
        self._proc = await asyncio.create_subprocess_exec(
            exe, "--headless=new", "--no-sandbox",
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run",
            *([f"--user-data-dir={self.profile_dir}"] if self.profile_dir else []),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            # its own session, so the whole process group can be killed:
            # chrome's zygote and utility children outlive the parent, and
            # four of them survived a test run and slowed every later run on
            # the box (they are why test_forms_end_to_end was "flaky under
            # load" and why the browser tests crept over their time caps)
            start_new_session=True)

    async def start(self):
        async with self._lock:
            if self._cdp and not self._cdp.ws.closed:
                return
            try:
                await self._version()
            except Exception:
                if not self.autolaunch:
                    raise BrowserError("cannot reach Chromium on " + self.endpoint)
                await self._launch()
                # A COLD START CAN TAKE LONGER THAN TEN SECONDS (12-24). The
                # wait was 40 x 0.25 s; the first Chromium on a loaded box,
                # with a fresh profile and nothing in the disk cache, went past
                # it, and the step failed with "Chromium did not start" while
                # the browser was still on its way (main CI: always the first
                # browser test of a run, 6 runs, after the port collisions were
                # gone). It now waits up to START_WAIT_S while the process is
                # alive, and stops at once, saying so, when it has exited.
                loop = asyncio.get_running_loop()
                end = loop.time() + START_WAIT_S
                while True:
                    await asyncio.sleep(0.25)
                    try:
                        await self._version()
                        break
                    except Exception:
                        pass
                    rc = self._proc.returncode if self._proc else None
                    if rc is not None:
                        raise BrowserError(
                            f"Chromium exited while starting (exit {rc})")
                    if loop.time() >= end:
                        raise BrowserError(
                            f"Chromium did not start within "
                            f"{int(START_WAIT_S)} seconds")
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.put(self.endpoint + "/json/new?about:blank")
                if r.status_code >= 400:  # older builds want GET
                    r = await c.get(self.endpoint + "/json/new?about:blank")
                r.raise_for_status()
                tgt = r.json()
            self._target_id = tgt.get("id")
            await self._attach(tgt["webSocketDebuggerUrl"])

    async def _attach(self, ws_url: str):
        """Drive one tab: connect, enable, accept page dialogs, set the
        download folder."""
        if self._cdp:
            try:
                await self._cdp.close()
            except Exception:
                pass
        self._cdp = CDP(await WebSocket.connect(ws_url))
        await self._cdp.call("Page.enable")
        await self._cdp.call("Runtime.enable")

        def _dialog(p, cdp=self._cdp):
            self.dialogs.append(str(p.get("message", ""))[:200])
            asyncio.ensure_future(cdp.call(
                "Page.handleJavaScriptDialog", {"accept": True}))
        self._cdp.handlers["Page.javascriptDialogOpening"] = _dialog
        if self.download_dir:
            os.makedirs(self.download_dir, exist_ok=True)
            try:
                await self._cdp.call("Page.setDownloadBehavior", {
                    "behavior": "allow", "downloadPath": self.download_dir})
            except BrowserError:
                pass

        # every request passes the URL policy before Chromium sends it
        # (survey 6, OpenClaw final-URL validation): a page can point a
        # download at http://169.254.169.254/ and Chromium would happily
        # write those bytes into the data dir. Request-stage interception
        # also covers each redirect hop; a blocked URL fails the request
        # and surfaces to the model as a page note.
        async def _gate(p, cdp=self._cdp):
            iid = p.get("requestId")
            url = (p.get("request") or {}).get("url") or ""
            try:
                await acheck_url(url)
            except BrowserError as e:
                self.dialogs.append(f"download blocked: {url[:160]} ({e})")
                try:
                    await cdp.call("Fetch.failRequest",
                                   {"requestId": iid,
                                    "errorReason": "AccessDenied"})
                except BrowserError:
                    pass
                return
            try:
                await cdp.call("Fetch.continueRequest",
                               {"requestId": iid})
            except BrowserError:
                pass

        def _fetch(p):
            asyncio.ensure_future(_gate(p))
        self._cdp.handlers["Fetch.requestPaused"] = _fetch
        try:
            await self._cdp.call("Fetch.enable", {
                "patterns": [{"urlPattern": "http://*",
                              "requestStage": "Request"},
                             {"urlPattern": "https://*",
                              "requestStage": "Request"}]})
        except BrowserError:
            self._cdp.handlers.pop("Fetch.requestPaused", None)

    async def close(self):
        if self._cdp:
            try:
                await self._cdp.call("Page.close", timeout=2)
            except Exception:
                pass
            await self._cdp.close()
            self._cdp = None
        proc, self._proc = self._proc, None
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.kill()
        if proc is not None:
            # the group is ours (start_new_session puts the child in a new
            # session, so its pgid is its pid): take chrome's zygote and
            # utility children with the parent, or a browser outlives every
            # run that used one.  getpgid is not used here because the pid
            # may already be reaped.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    @property
    def ax(self) -> AxPage:
        """The accessibility-tree layer: state, click and type by node id,
        event-based settle. One per session, rebuilt if the session changes."""
        if self._ax is None or self._ax._cdp_ref is not self._cdp:
            self._ax = AxPage(self)
        return self._ax

    async def use_site(self, url: str) -> None:
        """Point the browser at this site's own profile. The profile is read
        at launch, so a switch while a browser is up has to stop it: otherwise
        the next site opens inside the previous site's cookie jar."""
        if not self._profile_root:
            return
        want = site_profile_dir(self._profile_root, url)
        if not want or want == self.profile_dir:
            return
        if self._proc is not None or self._cdp is not None:
            await self.close()
        self.profile_dir = want

    async def reset(self):
        """Drop a wedged session and its process; the next call relaunches.
        Used when an action blew its deadline: half-answered CDP calls would
        otherwise pile up behind the one that never returned.

        This is the only place a page is genuinely destroyed, so it is the
        only place the typed-value memory is cleared: a page that timed out
        still displays what was typed, and clearing it on an ordinary call
        would hand back a picture of it."""
        self._typed = set()
        self._ax = None
        try:
            await self.close()
        except Exception:
            pass

    # -- actions --
    async def _eval(self, expr: str, timeout: float = 15):
        res = await self._cdp.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True},
            timeout=timeout)
        if res.get("exceptionDetails"):
            raise BrowserError("page script failed")
        return res.get("result", {}).get("value")

    async def goto(self, url: str, wait: float = 20) -> dict:
        url = await acheck_url(url)
        await self.start()
        try:   # headless Chrome announces itself; look like the phone's Chrome
            await self._cdp.call("Network.setUserAgentOverride",
                                 {"userAgent": USER_AGENT})
        except Exception:
            pass
        loaded = self._cdp.expect("Page.loadEventFired")
        res = await self._cdp.call("Page.navigate", {"url": url})
        if res.get("errorText"):
            raise BrowserError("navigation failed: " + res["errorText"])
        try:
            await asyncio.wait_for(loaded, wait)
        except asyncio.TimeoutError:
            pass  # slow page: read what is there
        # a redirect must not land somewhere forbidden
        final = await self._eval("location.href")
        try:
            await acheck_url(final)
        except BrowserError:
            await self._cdp.call("Page.navigate", {"url": "about:blank"})
            raise BrowserError("redirected to a blocked address")
        return {"url": final, "title": await self._eval("document.title") or ""}

    async def info(self) -> dict:
        return {"url": await self._eval("location.href") or "",
                "title": await self._eval("document.title") or ""}

    async def back(self, wait: float = 20) -> dict | None:
        """The previous entry of this tab's history, or None when there is
        none. BACK IS A NAVIGATION, SO IT GETS THE SAME ADDRESS CHECKS AS
        OPEN (12-19): the earlier entry is checked before the browser goes
        there and the landing is checked after, so going back cannot reach an
        address browser_open would have refused."""
        await self.start()
        hist = await self._cdp.call("Page.getNavigationHistory", {})
        idx = int(hist.get("currentIndex", 0) or 0)
        entries = hist.get("entries") or []
        if idx <= 0 or idx >= len(entries):
            return None
        prev = entries[idx - 1]
        await acheck_url(str(prev.get("url") or ""))
        loaded = self._cdp.expect("Page.loadEventFired")
        await self._cdp.call("Page.navigateToHistoryEntry",
                             {"entryId": prev.get("id")})
        try:
            await asyncio.wait_for(loaded, wait)
        except asyncio.TimeoutError:
            pass
        final = await self._eval("location.href")
        try:
            await acheck_url(final)
        except BrowserError:
            await self._cdp.call("Page.navigate", {"url": "about:blank"})
            raise BrowserError("redirected to a blocked address")
        return {"url": final, "title": await self._eval("document.title") or ""}

    async def text(self, limit: int = MAX_TEXT) -> str:
        await self.start()
        t = str(await self._eval(_TEXT_JS) or "")
        t = "\n".join(l.strip() for l in t.splitlines() if l.strip())
        return t[:limit]

    async def links(self) -> list[tuple[str, str]]:
        await self.start()
        raw = await self._eval(_LINKS_JS)
        return [tuple(x) for x in json.loads(raw or "[]")]

    async def click(self, selector: str = "", text: str = "") -> bool:
        """A real mouse click at the element's centre (a trusted gesture, so
        pop-ups, scripts and widgets react like they do for a person). Falls
        back to a script click for elements with no box."""
        await self.start()
        if selector:
            find = f"document.querySelector({_js_str(selector)})"
        elif text:
            find = ("Array.from(document.querySelectorAll("
                    "'a,button,input[type=submit],input[type=button],[role=button]'))"
                    ".find(x=>((x.innerText||x.value||'').toLowerCase())"
                    f".includes({_js_str(text.lower())}))")
        else:
            raise BrowserError("give a selector or text to click")
        box = await self._eval(
            "(()=>{let e=null;try{e=" + find + "}catch(x){}"
            "if(!e)return null;e.scrollIntoView({block:'center'});"
            "const r=e.getBoundingClientRect();"
            "return [r.left+r.width/2,r.top+r.height/2,r.width>0&&r.height>0]})()")
        if not box:
            return bool(text) and not selector and await self.click_label(text)
        if not isinstance(box, list):
            return True
        if box[2]:
            x, y = box[0], box[1]
            for typ, extra in (("mouseMoved", {}),
                               ("mousePressed", {"button": "left", "clickCount": 1}),
                               ("mouseReleased", {"button": "left", "clickCount": 1})):
                await self._cdp.call("Input.dispatchMouseEvent",
                                     {"type": typ, "x": x, "y": y, **extra})
            return True
        try:
            await self._eval("(()=>{const e=" + find + ";e.click();return true})()")
        except BrowserError:
            await asyncio.sleep(0.3)
        return True

    async def type(self, selector: str, value: str, submit: bool = False,
                   origin: str = "") -> bool:
        res = await self.fill([{"selector": selector, "value": value}], submit,
                              origin)
        return bool(res and res[0].get("ok"))

    # -- shared form ops run as page scripts --
    async def _js(self, expr: str):
        await self.start()
        return await self._eval(expr)

    async def _changed(self) -> None:
        await asyncio.sleep(0.5)

    _KEYS = {"Enter": (13, "\r"), "Tab": (9, ""), "Escape": (27, ""),
             "ArrowDown": (40, ""), "ArrowUp": (38, ""), "Backspace": (8, ""),
             "ArrowLeft": (37, ""), "ArrowRight": (39, ""), " ": (32, " ")}

    async def press(self, key: str) -> None:
        """A real key event, so forms submit and widgets react."""
        await self.start()
        code, text = self._KEYS.get(key, (0, ""))
        if not code:
            return await FormOps.press(self, key)
        base = {"key": key, "code": key, "windowsVirtualKeyCode": code,
                "nativeVirtualKeyCode": code}
        await self._cdp.call("Input.dispatchKeyEvent", {
            **base, "type": "keyDown" if not text else "keyDown", "text": text})
        await self._cdp.call("Input.dispatchKeyEvent", {**base, "type": "keyUp"})
        await self._changed()

    def _allowed_upload(self, path: str) -> str:
        real = os.path.realpath(path)
        for root in self.upload_roots:
            r = os.path.realpath(root)
            if real == r or real.startswith(r.rstrip(os.sep) + os.sep):
                if os.path.isfile(real):
                    return real
                raise BrowserError("no such file to upload")
        raise BrowserError("that file is outside the folders Stick may upload from")

    async def upload(self, selector: str, path: str) -> bool:
        await self.start()
        real = self._allowed_upload(path)
        doc = await self._cdp.call("DOM.getDocument", {"depth": 0})
        node = await self._cdp.call("DOM.querySelector", {
            "nodeId": doc["root"]["nodeId"],
            "selector": selector or "input[type=file]"})
        if not node.get("nodeId"):
            return False
        await self._cdp.call("DOM.setFileInputFiles", {
            "files": [real], "nodeId": node["nodeId"]})
        return True

    async def tabs(self, action: str = "list", index: int = -1,
                   url: str = "") -> list[dict]:
        """list, new (optionally with a url), switch, close."""
        await self.start()
        async with httpx.AsyncClient(timeout=5) as c:
            async def listing():
                r = await c.get(self.endpoint + "/json/list")
                return [t for t in r.json() if t.get("type") == "page"]
            pages = await listing()
            if action == "new":
                if url:
                    await acheck_url(url)
                r = await c.put(self.endpoint + "/json/new?about:blank")
                tgt = r.json()
                await self._attach(tgt["webSocketDebuggerUrl"])
                self._target_id = tgt.get("id")
                if url:
                    await self.goto(url)
                pages = await listing()
            elif action in ("switch", "close"):
                if not 0 <= index < len(pages):
                    raise BrowserError("no such tab")
                tgt = pages[index]
                if action == "switch":
                    await self._attach(tgt["webSocketDebuggerUrl"])
                    self._target_id = tgt.get("id")
                    await self._cdp.call("Page.bringToFront")
                else:
                    if len(pages) == 1:
                        raise BrowserError("that is the only tab")
                    await c.get(self.endpoint + "/json/close/" + tgt["id"])
                    if tgt.get("id") == self._target_id:
                        rest = [t for t in pages if t["id"] != tgt["id"]]
                        await self._attach(rest[0]["webSocketDebuggerUrl"])
                        self._target_id = rest[0]["id"]
                    pages = await listing()
        return [{"index": i, "title": t.get("title", ""), "url": t.get("url", ""),
                 "current": t.get("id") == self._target_id}
                for i, t in enumerate(pages)]

    def downloads(self) -> list[tuple[str, int]]:
        d = self.download_dir
        if not d or not os.path.isdir(d):
            return []
        out = []
        for n in sorted(os.listdir(d)):
            if n.endswith((".crdownload", ".tmp")):
                continue
            fp = os.path.join(d, n)
            if os.path.isfile(fp):
                out.append((n, os.path.getsize(fp)))
        return out

    async def screenshot(self, path: str, full: bool = False) -> str:
        await self.start()
        params = {"format": "png"}
        if full:
            params["captureBeyondViewport"] = True
        res = await self._cdp.call("Page.captureScreenshot", params, timeout=30)
        data = base64.b64decode(res.get("data", ""))
        if not data:
            raise BrowserError("empty screenshot")
        with open(path, "wb") as f:
            f.write(data)
        return path


# ---------- the in-app WebView backend ----------

class AppBrowser(FormOps):
    """Same interface as Browser, driven by the Stick app's WebView over
    its loopback bridge (the device has no Chromium for the app's user).
    One JSON line per call, {token, id, method, params}; see
    docs/APP_INTERFACE.md:

      open {url, timeout_ms?}     -> {final_url, title, text, timed_out}
      click {selector} | {text}   -> {clicked}
      type {selector, text}       -> {typed}
      screenshot {}               -> {png_base64, width, height}
      eval {js}                   -> {value}
      wait {ms}                   -> {waited}

    click/type/wait do not return page state, so the page is re-read with
    eval afterwards."""

    METHODS = ("open", "click", "type", "screenshot", "eval", "wait")

    def __init__(self, sock=None, host: str = "127.0.0.1", port: int = 7789,
                 token_file: str = ""):
        if sock is None:
            from .phone import AppSocket

            class _Bridge(AppSocket):
                METHODS = AppBrowser.METHODS
            sock = _Bridge(host, port, timeout=60.0, token_file=token_file)
        self.sock = sock
        self._page: dict = {"final_url": "", "title": "", "text": ""}

    async def _call(self, method: str, params: dict | None = None) -> dict:
        from .phone import PhoneError
        try:
            res = await self.sock.call(method, params or {})
        except PhoneError as e:
            raise BrowserError(str(e)) from e
        if not isinstance(res, dict):
            raise BrowserError("app browser gave no result")
        return res

    async def _eval_value(self, js: str):
        v = (await self._call("eval", {"js": js})).get("value", "")
        return v

    async def _js(self, expr: str):
        return await self._eval_value(expr)

    async def _changed(self) -> None:
        await self._after()

    async def upload(self, selector: str, path: str) -> bool:
        raise BrowserError("file upload is not available in the in-app browser")

    async def tabs(self, action: str = "list", index: int = -1, url: str = ""):
        raise BrowserError("tabs are not available in the in-app browser")

    def downloads(self):
        return []

    async def _refresh(self) -> None:
        raw = await self._eval_value(_STATE_JS)
        try:
            d = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (ValueError, TypeError):
            d = {}
        self._page = {"final_url": str(d.get("u") or ""),
                      "title": str(d.get("t") or ""),
                      "text": str(d.get("x") or "")}

    async def start(self):
        return None

    async def close(self):
        return None

    @staticmethod
    def _load_error(res: dict) -> str:
        """The net:: or ERR_ code when the WebView landed on its own error
        page instead of the site, else ''."""
        head = (str(res.get("title") or "") + " "
                + str(res.get("text") or "")[:400])
        m = re.search(r"(?:net::)?ERR_[A-Z0-9_]{4,}", head)
        if m:
            return m.group(0)
        if res.get("timed_out") and not str(res.get("text") or "").strip():
            return "timed out with no content"
        return ""

    async def goto(self, url: str, wait: float = 20) -> dict:
        url = await acheck_url(url)
        res = await self._call("open", {"url": url,
                                        "timeout_ms": int(wait * 1000)})
        bad = self._load_error(res)
        sp = urllib.parse.urlsplit(url)
        if bad and sp.scheme == "https" and not sp.path.endswith("/") \
                and not sp.query and not sp.fragment:
            # some sites redirect /js to an absolute http://.../js/ the
            # WebView refuses: ask for the canonical slash form directly
            alt = urllib.parse.urlunsplit(sp._replace(path=sp.path + "/"))
            res2 = await self._call("open", {"url": alt,
                                             "timeout_ms": int(wait * 1000)})
            if not self._load_error(res2):
                res, bad, url = res2, "", alt
        final0 = str(res.get("final_url") or url)
        try:
            await acheck_url(final0)
        except BrowserError:
            self._page = {"final_url": "", "title": "", "text": ""}
            try:
                await self._call("open", {"url": "about:blank"})
            except BrowserError:
                pass
            raise BrowserError("redirected to a blocked address")
        if bad:
            raise BrowserError(f"the page failed to load ({bad}) at {final0}")
        if sp.scheme == "https" and final0.lower().startswith("http://"):
            raise BrowserError("the page redirected from https to plain "
                               f"http ({final0}), which the app refuses")
        self._page = {"final_url": str(res.get("final_url") or url),
                      "title": str(res.get("title") or ""),
                      "text": str(res.get("text") or "")}
        try:
            await acheck_url(self._page["final_url"])
        except BrowserError:
            self._page = {"final_url": "", "title": "", "text": ""}
            try:
                await self._call("open", {"url": "about:blank"})
            except BrowserError:
                pass
            raise BrowserError("redirected to a blocked address")
        return {"url": self._page["final_url"], "title": self._page["title"]}

    async def info(self) -> dict:
        return {"url": self._page["final_url"], "title": self._page["title"]}

    async def back(self, wait: float = 20) -> dict | None:
        """history.back() in the WebView, then the page re-read. The bridge
        has no history call, so a back that did not move (no earlier page)
        is told by the address staying put, and the landing gets the same
        address check as open (12-19)."""
        before = self._page.get("final_url", "")
        await self._eval_value("history.back(); true")
        await self._call("wait", {"ms": 800})
        await self._refresh()
        after = self._page.get("final_url", "")
        if not after or after == before:
            return None
        try:
            await acheck_url(after)
        except BrowserError:
            self._page = {"final_url": "", "title": "", "text": ""}
            try:
                await self._call("open", {"url": "about:blank"})
            except BrowserError:
                pass
            raise BrowserError("redirected to a blocked address")
        return {"url": after, "title": self._page["title"]}

    async def text(self, limit: int = MAX_TEXT) -> str:
        t = "\n".join(l.strip() for l in self._page["text"].splitlines()
                      if l.strip())
        return t[:limit]

    async def links(self) -> list[tuple[str, str]]:
        raw = await self._eval_value(_LINKS_JS)
        try:
            rows = json.loads(raw) if isinstance(raw, str) else list(raw)
        except (ValueError, TypeError):
            rows = []
        return [tuple(x) for x in rows][:60]

    async def _after(self) -> None:
        await self._call("wait", {"ms": 600})
        await self._refresh()
        for _ in range(4):
            # a form post is mid-navigation: the page reads empty for a
            # moment. That is not a blocked address; wait and read again
            if self._page["final_url"] not in ("", "about:blank"):
                break
            await self._call("wait", {"ms": 700})
            await self._refresh()
        if self._page["final_url"] in ("", "about:blank"):
            raise BrowserError("the page did not finish loading, try "
                               "browser_state to see where it is")
        try:
            await acheck_url(self._page["final_url"])
        except BrowserError:
            self._page = {"final_url": "", "title": "", "text": ""}
            raise BrowserError("redirected to a blocked address")

    async def click(self, selector: str = "", text: str = "") -> bool:
        if not selector and not text:
            raise BrowserError("give a selector or text to click")
        try:
            res = await self._call("click", {"selector": selector} if selector
                                   else {"text": text})
        except BrowserError as e:
            # the bridge reports "nothing clickable matched" as an error:
            # for a label text, try the page-script routes before giving up
            msg = str(e).lower()
            if "nothing clickable" in msg or "no match" in msg \
                    or "not found" in msg:
                if text and not selector and await self.click_label(text):
                    return True
                return False
            raise
        if not res.get("clicked"):
            # "click Large": the text is a label of a radio, checkbox or
            # option, which the bridge's own text click does not match
            return bool(text) and not selector and await self.click_label(text)
        await self._after()
        return True

    async def type(self, selector: str, value: str, submit: bool = False,
                   origin: str = "") -> bool:
        # origin is not re-asserted here: the WebView bridge has no page
        # script channel, so the exact-origin check happens in the resolver
        # before this call and nowhere else. The credential never reaches
        # this line without it.
        res = await self._call("type", {"selector": selector, "text": value})
        if not res.get("typed"):
            return False
        if submit:
            await self._eval_value(
                f"(()=>{{const e=document.querySelector({_js_str(selector)});"
                "if(e&&e.form){e.form.requestSubmit?e.form.requestSubmit():"
                "e.form.submit()}return 1})()")
            await self._after()
        return True

    async def screenshot(self, path: str, full: bool = False) -> str:
        res = await self._call("screenshot", {})
        data = base64.b64decode(res.get("png_base64") or "")
        if not data:
            raise BrowserError("empty screenshot")
        with open(path, "wb") as f:
            f.write(data)
        return path


class AutoBrowser:
    """Picks the backend on first use: the app WebView when its socket
    answers browser calls, else Chromium over CDP."""

    def __init__(self, app_browser: AppBrowser, cdp: Browser, mode: str = "auto"):
        self.app, self.cdp, self.mode = app_browser, cdp, mode
        self._pick = None

    async def _backend(self):
        if self._pick is None:
            if self.mode == "app":
                self._pick = self.app
            elif self.mode == "cdp":
                self._pick = self.cdp
            else:
                try:
                    await self.app._call("wait", {"ms": 0})
                    self._pick = self.app
                except BrowserError:
                    self._pick = self.cdp
        return self._pick

    async def use_site(self, url):
        """Forward the site switch to the picked backend. Without this the
        switch is dead in the path that ships: every tool call goes through
        run(name, args, app.browser, ...) and app.browser is an AutoBrowser,
        so a use_site that only exists on the CDP Browser is never reached."""
        b = await self._backend()
        use = getattr(b, "use_site", None)
        if use is not None:
            await use(url)

    async def _eval(self, expr, timeout=15):
        """Forward a page script to the picked backend. The app WebView has no
        script channel, so it raises rather than pretending: the vault fill
        refuses to type a saved credential anywhere it cannot re-check the
        origin inside the page."""
        b = await self._backend()
        ev = getattr(b, "_eval", None)
        if ev is None:
            raise BrowserError("this browser cannot run a page script")
        return await ev(expr, timeout)

    async def goto(self, url, wait=20):
        return await (await self._backend()).goto(url, wait)

    async def info(self):
        return await (await self._backend()).info()

    async def back(self, wait=20):
        return await (await self._backend()).back(wait)

    async def text(self, limit=MAX_TEXT):
        return await (await self._backend()).text(limit)

    async def links(self):
        return await (await self._backend()).links()

    async def click(self, selector="", text=""):
        return await (await self._backend()).click(selector, text)

    async def type(self, selector, value, submit=False, origin=""):
        b = await self._backend()
        if origin:
            return await b.type(selector, value, submit, origin=origin)
        return await b.type(selector, value, submit)

    async def screenshot(self, path, full=False):
        return await (await self._backend()).screenshot(path, full)

    async def fill(self, fields, submit=False, origin=""):
        b = await self._backend()
        return await b.fill(fields, submit, origin)

    async def wait_for(self, selector="", text="", gone=False, timeout=10):
        return await (await self._backend()).wait_for(selector, text, gone, timeout)

    async def press(self, key):
        return await (await self._backend()).press(key)

    async def dismiss(self):
        return await (await self._backend()).dismiss()

    async def click_label(self, text):
        return await (await self._backend()).click_label(text)

    async def has_form(self):
        return await (await self._backend()).has_form()

    async def state(self, limit=60):
        return await (await self._backend()).state(limit)

    async def scroll(self, direction="down"):
        return await (await self._backend()).scroll(direction)

    async def upload(self, selector, path):
        return await (await self._backend()).upload(selector, path)

    async def tabs(self, action="list", index=-1, url=""):
        return await (await self._backend()).tabs(action, index, url)

    def downloads(self):
        return (self._pick or self.cdp).downloads() if self._pick else self.cdp.downloads()

    async def ax_page(self):
        """The AX layer when Chromium is the backend; the app WebView has no
        accessibility tree to read, so it keeps the stamped-element path."""
        b = await self._backend()
        return b.ax if b is self.cdp else None

    async def reset(self):
        """Drop the process and relaunch blank.

        This is the only place a page is genuinely destroyed, so it is the
        only place the typed-value memory is cleared: a page that timed out
        still displays what was typed, and clearing it on an ordinary call
        would hand back a picture of it."""
        self._typed = set()
        await self.cdp.reset()

    async def close(self):
        await self.cdp.close()


# ---------- tool family ----------

def _fn(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props, "required": required}}}


BROWSER_TOOLS = [
    _fn("browser_open", "Open a web page in a real headless browser (runs "
        "JavaScript) and return its visible text. Use when plain web fetch "
        "returns an empty or script-only page. Not for web search: use "
        "web_search for that (search engine pages block headless "
        "browsers). A BLOCKED result means the page was a bot check, not "
        "content.",
        {"url": {"type": "string"}}, ["url"]),
    _fn("browser_click", "Click an element on the open page by CSS selector or "
        "visible text, then return the new page text.",
        {"selector": {"type": "string"}, "text": {"type": "string"},
         "id": {"type": "integer"}}, []),
    _fn("browser_type", "Type into a form field on the open page by CSS "
        "selector; optionally submit the form.",
        {"selector": {"type": "string"}, "id": {"type": "integer"},
         "value": {"type": "string"},
         "submit": {"type": "boolean"}}, ["value"]),
    _fn("browser_fill", "Fill several form fields at once, then optionally "
        "submit. Each field is {selector or label, value}: text, textarea, "
        "select (option value or visible text), checkbox (true or false), "
        "radio (the option's value or label). The label can be the field's "
        "visible label, placeholder or name when no selector is known. "
        "For a password or other secret, write {{secret:NAME}} as the value: "
        "the real value is filled in for you and never shown. "
        "Does not do file uploads (use browser_upload).",
        {"fields": {"type": "array", "items": {"type": "object", "properties": {
            "selector": {"type": "string"}, "id": {"type": "integer"},
            "label": {"type": "string"}, "value": {}}}},
         "submit": {"type": "boolean"}}, ["fields"]),
    _fn("browser_wait", "Wait until something appears (or disappears) on the "
        "page: a CSS selector, some text, or both. Use after a click that "
        "loads content with script. Returns the page text when it is there.",
        {"selector": {"type": "string"}, "text": {"type": "string"},
         "gone": {"type": "boolean"}, "seconds": {"type": "number"}}, []),
    _fn("browser_press", "Press a key on the focused element: Enter, Tab, "
        "Escape, ArrowDown, ArrowUp, Backspace.",
        {"key": {"type": "string"}}, ["key"]),
    _fn("browser_back", "Go back to the previous page in this tab, like the "
        "browser's back button; the page is returned.", {}, []),
    _fn("browser_dismiss", "Close a cookie banner, consent box or pop-up that "
        "covers the page.", {}, []),
    _fn("browser_scroll", "Scroll the page: down, up, top or bottom; the new "
        "text is returned (lazy content loads as you scroll).",
        {"direction": {"type": "string"}}, []),
    _fn("browser_upload", "Attach a file from Stick's data folder to a file "
        "input on the page.",
        {"selector": {"type": "string"}, "id": {"type": "integer"},
         "path": {"type": "string"}}, ["path"]),
    _fn("browser_tabs", "Work with browser tabs: action list, new (with an "
        "optional url), switch or close (with index).",
        {"action": {"type": "string"}, "index": {"type": "integer"},
         "url": {"type": "string"}}, []),
    _fn("browser_downloads", "List files the browser downloaded. Waits a few "
        "seconds for a download that is still coming in.",
        {"seconds": {"type": "number"}}, []),
    _fn("browser_state", "List the visible clickable and typeable elements "
        "on the open page, each with a number. Then use that number as id in "
        "browser_click, browser_type, browser_fill or browser_upload. Prefer "
        "this over guessing CSS selectors. Numbers change after the page "
        "changes, so call it again then.", {}, []),
    _fn("browser_links", "List links on the open page.", {}, []),
    _fn("browser_reset", "Start over with a blank browser: closes the page, "
        "drops the session, and forgets any value typed into it. Use it when "
        "a screenshot is refused, or when a flow is finished and the next one "
        "should not inherit this page.", {}, []),
    _fn("browser_vault", "Fill a field on the open page from a saved "
        "credential without ever seeing it. action=list names the saved "
        "items and any sites the owner always-allowed them on; action=fill "
        "types one into the field you name when the page's origin is the one "
        "the item is bound to or one he allowed. On any other site nothing "
        "is typed: the owner is sent a one-time approval link (allow once or "
        "always allow), and the same fill works after he taps it. "
        "action=revoke (name, origin) takes back an always-allow when he "
        "asks. The result says how many fields were filled and never the "
        "value.",
        {"action": {"type": "string", "enum": ["list", "fill", "revoke"]},
         "name": {"type": "string"},
         "selector": {"type": "string"},
         "origin": {"type": "string"}}, ["action"]),
    _fn("browser_screenshot", "Save a PNG screenshot of the open page and "
        "return its file name.",
        {"full": {"type": "boolean"}}, []),
]

BROWSER_TOOL_NAMES = {t["function"]["name"] for t in BROWSER_TOOLS}


_APP_UNSUPPORTED = ("browser_tabs", "browser_upload", "browser_downloads")


def tools(app_only: bool = False) -> list[dict]:
    """The tool list. The in-app browser has no tabs, uploads or download
    list, so offering them only makes the model call them and fail."""
    return [t for t in BROWSER_TOOLS
            if not (app_only and t["function"]["name"] in _APP_UNSUPPORTED)]


def _wrap(text: str, source: str = "") -> str:
    try:
        from .tools import wrap_untrusted
        return wrap_untrusted(text, source)
    except Exception:  # standalone fallback, same escape case-insensitively
        body = re.sub(r"<\s*/?\s*untrusted\b[^>]*>",
                      lambda m: "<\\" + m.group(0)[1:], text or "", flags=re.I)
        attr = f' source="{source}"' if source else ""
        return f"<untrusted{attr}>\n{body}\n</untrusted>"


USER_AGENT = ("Mozilla/5.0 (Linux; Android 14; SM-A346E) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/157.0.0.0 Mobile Safari/537.36")

_BLOCK_TITLE = re.compile(
    r"(?i)^\s*(log ?in|sign ?in|just a moment|attention required|access denied|"
    r"are you a (human|robot)|verify you are|robot check|captcha|"
    r"before you continue|consent|403|forbidden|too many requests|"
    r"security check|checking your browser)\b")
_BLOCK_TEXT = re.compile(
    r"(?i)(bots use|unusual traffic|verify (that )?you are (a )?human|"
    r"complete the (captcha|security check)|i'?m not a robot|"
    r"enable javascript and cookies|automated queries|"
    r"access (to this page )?has been denied|please solve|"
    r"cf-browser-verification|ddos protection by|"
    r"accept (all )?cookies to continue|we use cookies and similar)")


def blocked_reason(title: str, url: str, text: str) -> str:
    """Return why a page looks like a bot wall, consent or login page
    instead of content, or "" when it looks fine. Heuristic: a wrong
    "blocked" only costs one retry, a missed one gives a wrong answer."""
    if _BLOCK_TITLE.search(title or ""):
        return f'title "{title.strip()[:60]}"'
    if len((text or "").strip()) < 25 and re.search(
            r"(?i)captcha|robot|challenge|denied|sorry", title or ""):
        return f'empty page titled "{(title or "").strip()[:60]}"'
    if "/sorry" in (url or "") and len(text or "") < 1500:
        return "search engine challenge address"
    head = (text or "")[:1500]
    m = _BLOCK_TEXT.search(head)
    if m and len(text or "") < 3000:
        return f'page says "{m.group(0)[:50]}"'
    if re.search(r"(?i)/(login|signin|sign-in|captcha|challenge|consent)\b",
                 url or "") and len(text or "") < 1500:
        return "login or challenge address"
    return ""


async def _page(b: Browser, info: dict | None = None) -> str:
    """Page body for the model, headed with the real title and final URL.
    A likely bot wall comes back as a blocked result, not as content."""
    info = info or await b.info()
    text = await b.text()
    why = blocked_reason(info["title"], info["url"], text)
    if why and re.search(r"(?i)log ?in|sign ?in", why) \
            and hasattr(b, "has_form") and await b.has_form():
        # a login page with a real form is where he asked to go, not a
        # bot wall: hand it over so the form can be filled
        return _wrap(f"{info['title']}\n{info['url']}\n\n"
                     "(This is a login or sign-in form. Use browser_state, "
                     f"then browser_fill.)\n\n{text}", info["url"])
    if why:
        return (f"BLOCKED: this looks like a bot wall, consent or login "
                f"page ({why}), not the content. Final URL: {info['url']}. "
                "Do not answer from it. Try another search engine or "
                "source.")
    return _wrap(f"{info['title']}\n{info['url']}\n\n{text}", info["url"])


async def _settle(b: Browser, wait: float = 0.6):
    await asyncio.sleep(wait)


def _by_id(v) -> str:
    try:
        return f'[data-stick-id="{int(v)}"]'
    except (TypeError, ValueError):
        return ""


def _ids_to_selectors(args: dict) -> dict:
    """An element number from browser_state becomes its selector."""
    args = dict(args or {})
    if args.get("id") not in (None, ""):
        args["selector"] = _by_id(args["id"]) or args.get("selector", "")
    if isinstance(args.get("fields"), list):
        args["fields"] = [
            ({**f, "selector": _by_id(f["id"]) or f.get("selector", "")}
             if isinstance(f, dict) and f.get("id") not in (None, "") else f)
            for f in args["fields"]]
    return args


class Fail(str):
    """A tool result that means the step did not work. Still a plain
    string for the model; callers that need a status check the type."""


STEP_TIMEOUT = 90.0   # one tool call: a page that cannot finish in this is wedged


def _remember_typed(b, value) -> None:
    """Register a value the browser typed into a page with the shared
    redactor, so no later result can hand it back. A page that echoes what it
    was given (a confirmation line, a summary of the address just entered)
    turns the next read into a channel from the page to the model and from
    there into the transcript. The redactor's own floor keeps a short value out
    of the literal filter, where masking it would mangle every result that
    happens to contain those letters."""
    v = str(value or "")
    try:
        _register_secret(v)
    except Exception:      # a redactor problem must never break the page step
        pass
    # and remember it on the session, because a screenshot is pixels: the
    # redactor is text, so the only safe thing to do with a picture of a page
    # that holds a value this session typed is refuse it
    try:
        if v:
            if getattr(b, "_typed", None) is None:
                b._typed = set()
            b._typed.add(v)
    except Exception:
        pass


def _screenshot_refusal(b) -> str:
    """Why a screenshot must not be taken now, or "" when it may.

    The redaction boundary is text. A page that displays a value this session
    typed is, in a screenshot, a picture of that value, and scrubbing pixels
    needs OCR of the region: a scrubber that misses one is worse than a
    refusal because it looks safe. So a session that has typed anything does
    not hand back a picture of the page it typed into; it says so and points
    at the read that does pass through the redactor.
    """
    if getattr(b, "_vault_filled", False):
        return ("refusing to screenshot: a saved credential was typed into "
                "this page, and a screenshot is pixels, which the redactor "
                "cannot scrub. Call browser_open to leave the page, or "
                "browser_reset to start a blank session.")
    typed = getattr(b, "_typed", None) or set()
    if not typed:
        return ""
    return ("refusing to screenshot: this session typed a value into the page, "
            "and a screenshot is pixels, which the redactor cannot scrub. Use "
            "browser_state for this page - it passes through the boundary - or "
            "call browser_reset to start a blank session, which forgets what "
            "was typed.")


async def run(name: str, args: dict, b: Browser, out_dir: str = ".",
              deadline: float = STEP_TIMEOUT) -> str:
    """Execute one browser tool under a deadline. Never raises; errors come
    back as text. A step that blows the deadline is a clean failure and the
    browser is reset, so the next call never queues behind a CDP call that
    never returned."""
    try:
        out = await asyncio.wait_for(
            _run_inner(name, dict(args or {}), b, out_dir), deadline)
        # the boundary for this family: a value typed into the page never
        # leaves here, whichever tool reads the page that now holds it
        if isinstance(out, str):
            return type(out)(_redact_text(out))
        return out
    except asyncio.TimeoutError:
        reset = getattr(b, "reset", None)
        if reset is not None:
            try:
                await reset()
            except Exception:
                pass
        return (f"error: the page stopped responding after {deadline:.0f}s. The "
                "browser was restarted. That step may or may not have reached the "
                "page, so check before repeating anything that sends or pays.")
    except AxError as e:
        return f"error: browser: {e}"


async def _ax_for(b):
    """The accessibility-tree layer for this backend, or None (the app
    WebView has none, and a stub in tests has neither)."""
    getter = getattr(b, "ax_page", None)
    if getter is not None:
        try:
            return await getter()
        except Exception:
            return None
    return getattr(b, "ax", None)


def _node(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


async def _resolve_ids(ax, args: dict) -> dict:
    """browser_fill/browser_upload take selectors; a node id from
    browser_state becomes the element's own selector."""
    args = dict(args)
    fields = args.get("fields")
    if isinstance(fields, list):
        out = []
        for f in fields:
            if isinstance(f, dict) and f.get("id") not in (None, "") and not f.get("selector"):
                nid = _node(f.get("id"))
                sel = await ax.selector_for(nid) if nid in ax.last else ""
                if sel:
                    f = {k: v for k, v in f.items() if k != "id"}
                    f["selector"] = sel
            out.append(f)
        args["fields"] = out
    if args.get("id") not in (None, "") and not args.get("selector"):
        nid = _node(args.get("id"))
        if nid in ax.last:
            sel = await ax.selector_for(nid)
            if sel:
                args.pop("id", None)
                args["selector"] = sel
    return args


async def _ax_tool(name: str, args: dict, b, ax, out_dir: str):
    """One tool on the accessibility-tree path. None means: the older path
    (a selector or text call, or an id this session never printed)."""
    if name == "browser_state":
        if ax.broken:
            return None
        try:
            text = await ax.state()
            info = await ax._info()
        except AxError:
            # a Chrome that cannot answer the accessibility tree keeps the
            # older stamped-element path rather than failing the look
            ax.failures += 1
            ax.broken = ax.failures >= 2
            return None
        ax.failures = 0
        return _wrap(text, info.get("url") or "")
    if name == "browser_press":
        line = await ax.press(str(args.get("key") or ""))
        return _wrap(line + "\n\n" + await _page(b))
    if ax.broken:
        return None
    node = _node(args.get("id"))
    if node is None or node not in ax.last:
        return None
    if name == "browser_click":
        line = await ax.click(node)
        return _wrap(line + "\n\n" + await _page(b))
    if name == "browser_type":
        if args.get("submit"):
            return None      # the form filler submits; Enter would not always
        _raw = str(args.get("value", ""))
        try:
            _url = str((await ax._info()).get("url") or "")
            value = await _credential_for(_raw, _url)
        except secrets.SecretError as e:
            return Fail(f"error: {e}")
        # THE PAGE CAN MOVE BETWEEN THE CHECK AND THE TYPING: ask again, so a
        # credential checked for one origin is never typed into another.
        if secrets.has_placeholder(_raw):
            try:
                _again = str((await ax._info()).get("url") or "")
            except AxError:
                _again = ""
            if _origin_of(_again) != _origin_of(_url):
                return Fail("error: the page moved to another origin while "
                            "the value was being filled, so nothing was "
                            "typed")
        _remember_typed(b, value)
        line = await ax.type(node, value, False)
        return _wrap(line + "\n\n" + await _page(b))
    return None


def _origin_of(url: str) -> str:
    """scheme://host[:port] from a page URL, and "" when there is none. The
    vault fill binds to this string exactly, so a missing scheme or a
    javascript: URL matches nothing."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}".lower()


def _is_consent_page(url: str) -> bool:
    """True for a one-time consent page on this box's public origin (/c/,
    /s/, /f/, /r/). The agent's browser never opens one: a tap there is the
    owner's answer, and the thing that asked must not be able to give it -
    an Always allow pressed by the agent would be a permission it granted
    itself (issue 100, piece 1)."""
    try:
        from . import consent as _cns
        base = _cns.base_url()
    except Exception:                            # noqa: BLE001
        base = ""
    if not base:
        return False
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
        w = urllib.parse.urlsplit(base)
    except ValueError:
        return False
    def _where(p):
        try:
            port = p.port
        except ValueError:
            port = None
        scheme = (p.scheme or "").lower()
        return ((p.hostname or "").rstrip("."),
                port or {"http": 80, "https": 443}.get(scheme))
    if not u.hostname or _where(u) != _where(w):
        return False
    path = urllib.parse.unquote(u.path or "")
    root = (w.path or "").rstrip("/")
    if root and not path.startswith(root + "/"):
        return False
    path = path[len(root):]
    while "//" in path:
        path = path.replace("//", "/")
    return path.startswith(("/c/", "/s/", "/f/", "/r/"))


async def _credential_for(text, url: str, cache: dict | None = None):
    """THE ONE BROWSER CREDENTIAL-FILL RESOLVER (12-17).

    Every path that types a saved value into a page - browser_type on the
    accessibility path, browser_type on the selector path and the whole-form
    browser_fill - asks this, and it asks for the exact origin the page is
    on. browser_vault's fill is the reference behaviour: it already refused
    any page that was not the origin the item was bound to, and the other
    three were still on the host-only lookup. A non-placeholder value passes
    through unchanged.

    ANOTHER SITE GOES THROUGH THE OWNER'S TAP (issue 100, piece 1): each
    placeholder is resolved by vaultgate.value_for, which fills on a saved or
    always-allowed origin, spends a one-time Allow he gave for exactly this
    item here, or opens the /c/ gate and raises. `cache` holds what one call
    already resolved, so a form that names the same item twice spends one
    approval, not two.
    """
    if not isinstance(text, str) or not secrets.has_placeholder(text):
        return text
    origin = _origin_of(url)
    if not origin:
        raise secrets.SecretError(
            "this page has no http(s) origin, so a saved credential cannot "
            "be bound to it")
    from . import vaultgate
    got = cache if cache is not None else {}
    for n in secrets.placeholder_names(text):
        if n not in got:
            got[n] = await vaultgate.value_for(n, origin)
    return secrets.substitute(text, got)

_FILL_JS = """(() => {
  const want = %s, sel = %s, val = %s;
  if (location.origin !== want) return "origin-moved";
  const el = document.querySelector(sel);
  if (!el) return "no-field";
  el.focus();
  el.value = val;
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
  return el.value === val ? "ok" : "not-set";
})()"""


def _json_result(**kw) -> str:
    return json.dumps(kw, sort_keys=True)


async def _vault_tool(args: dict, b) -> str:
    """The model-blind fill. The value is resolved in this process, checked
    against the item's exact bound origin, and typed by a script that
    re-asserts the origin inside the page before it writes anything: a
    redirect between the check here and the write there is the whole attack,
    so the page checks again. The result never carries the value."""
    action = str(args.get("action") or "")
    if action == "list":
        items = []
        for it in secrets.listing():
            row = {"name": it["name"], "kind": secrets.kind_of(it["name"]),
                   "origins": secrets.origins_of(it["name"])}
            if it.get("allowed_by_tap"):
                row["allowed_by_tap"] = list(it["allowed_by_tap"])
            items.append(row)
        return _json_result(items=items)
    if action == "revoke":
        # REVOKING ONLY NARROWS (issue 100, piece 1), so the model may do it
        # when he asks. Nothing here, or anywhere the model reaches, adds one.
        name = str(args.get("name") or "")
        origin = str(args.get("origin") or "").strip().rstrip("/").lower()
        if not name or not origin:
            return Fail("error: browser_vault revoke needs name and origin")
        try:
            gate = ""
            for g in secrets.granted_of(name):
                if g.get("origin") == origin:
                    gate = str(g.get("gate") or "")
            done = secrets.revoke_origin(name, origin)
        except secrets.SecretError as e:
            return Fail(f"error: {e}")
        if done:
            try:
                from . import consent as _cns
                if _cns.configured():
                    _cns.note(gate, "revoked", "revoke",
                              _cns.vault_reason(name, origin, "revoke"))
            except Exception:                    # noqa: BLE001
                pass
        return _json_result(name=name, origin=origin, revoked=bool(done))
    if action != "fill":
        return Fail("error: browser_vault takes action list, fill or revoke")
    name = str(args.get("name") or "")
    sel = str(args.get("selector") or "")
    if not name or not sel:
        return Fail("error: browser_vault fill needs name and selector")
    try:
        info = await b.info()
        origin = _origin_of(str((info or {}).get("url") or ""))
    except Exception as e:                       # noqa: BLE001 - page gone
        return Fail(f"error: cannot read the page origin ({type(e).__name__})")
    if not origin:
        return Fail("error: the page has no http(s) origin to bind to")
    try:
        from . import vaultgate
        value = await vaultgate.value_for(name, origin)
    except secrets.SecretError as e:
        return Fail(f"error: {e}")
    _remember_typed(b, value)
    script = _FILL_JS % (_js_str(origin), _js_str(sel), _js_str(value))
    try:
        out = str(await b._eval(script, timeout=10) or "")
    except Exception as e:                       # noqa: BLE001 - page gone
        return Fail(f"error: the fill did not run ({type(e).__name__})")
    ok = out == "ok"
    if ok:
        # a screenshot of a page that now holds a saved value is refused
        # until the page is left: pixels cannot be scrubbed
        try:
            b._vault_filled = True
        except Exception:                        # noqa: BLE001
            pass
    return _json_result(filled_fields=1 if ok else 0,
                        kind=secrets.kind_of(name), origin=origin,
                        success=ok, why=None if ok else out)


async def _run_inner(name: str, args: dict, b, out_dir: str) -> str:
    ax = await _ax_for(b)
    if ax is not None:
        try:
            out = await _ax_tool(name, args, b, ax, out_dir)
        except AxError:
            raise
        if out is not None:
            return out
        if name in ("browser_fill", "browser_upload", "browser_type"):
            args = await _resolve_ids(ax, args)
    args = _ids_to_selectors(args)
    try:
        if name == "browser_open":
            if _is_consent_page(str(args.get("url", ""))):
                return Fail("error: that is one of the owner's one-time "
                            "approval pages. The browser does not open "
                            "those: only he answers them.")
            use = getattr(b, "use_site", None)
            if use is not None:
                await use(str(args.get("url", "")))
            try:
                b._vault_filled = False
            except Exception:                    # noqa: BLE001
                pass
            info = await b.goto(str(args.get("url", "")))
            if ax is not None:
                try:
                    await ax.settle(cap_ms=3000)   # a script-heavy page is not done at load
                except AxError:
                    pass
            return await _page(b, info)
        if name == "browser_click":
            ok = await b.click(str(args.get("selector", "")), str(args.get("text", "")))
            if not ok:
                amb = str(getattr(b, "last_click", "")).startswith("ambiguous")
                return Fail(
                    "error: Several things match that text. Call browser_state and "
                    "click the one you want by number." if amb else
                    ("error: Nothing matched to click. Call browser_state to see "
                     "what is on the page now and click by number."
                     if not args.get("id") else
                     "error: No element with that number. The page changed: "
                     "call browser_state again."))
            await _settle(b)
            return await _page(b)
        if name == "browser_type":
            _raw = str(args["value"])
            try:
                _url = str((await b.info()).get("url", "") or "")
                _val = await _credential_for(_raw, _url)
            except secrets.SecretError as e:
                return Fail(f"error: {e}")
            # the origin is handed to the filler only when a credential was
            # resolved, so the page re-asserts exactly the check that passed
            _org = _origin_of(_url) if secrets.has_placeholder(_raw) else ""
            if _org:
                ok = await b.type(str(args["selector"]), _val,
                                  bool(args.get("submit")), origin=_org)
            else:
                ok = await b.type(str(args["selector"]), _val,
                                  bool(args.get("submit")))
            if not ok:
                return "error: No such field on the page."
            if args.get("submit"):
                await _settle(b)
                return await _page(b)
            return "Typed."
        if name == "browser_fill":
            fields = args.get("fields")
            if not isinstance(fields, list) or not fields:
                return "error: Missing argument: 'fields'"
            clean = [{"selector": str(f.get("selector") or ""),
                      "label": str(f.get("label") or ""),
                      "value": f.get("value", "")}
                     for f in fields if isinstance(f, dict)]
            _org = ""
            try:
                _url = (await b.info()).get("url", "")
                _seen: dict = {}
                for f in clean:
                    _had = secrets.has_placeholder(f["value"])
                    f["value"] = await _credential_for(f["value"], _url,
                                                       _seen)
                    if _had and not _org:
                        _org = _origin_of(_url)
                    if isinstance(f["value"], str) and f["value"]:
                        _remember_typed(b, f["value"])
            except secrets.SecretError as e:
                return Fail(f"error: {e}")
            if _org:
                res = await b.fill(clean, bool(args.get("submit")), origin=_org)
            else:
                res = await b.fill(clean, bool(args.get("submit")))
            if not res:
                return Fail("FAILED: nothing was filled. Call browser_state to see the fields.")
            lines = [("ok " if r.get("ok") else "FAILED ") + str(r.get("k"))
                     + ("" if r.get("ok") else f" ({r.get('why', 'not set')})")
                     for r in res]
            body = "\n".join(lines)
            if res and all(not r.get("ok") for r in res):
                body = "error: every field failed:\n" + body
                if args.get("submit"):
                    return body + "\n" + await _page(b)
                return body
            if args.get("submit"):
                return body + "\n" + await _page(b)
            return body or "error: Nothing filled."
        if name == "browser_wait":
            try:
                secs = float(args.get("seconds") or 10)
            except (TypeError, ValueError):
                return "error: browser_wait needs a numeric seconds"
            ok = await b.wait_for(str(args.get("selector", "")),
                                  str(args.get("text", "")),
                                  bool(args.get("gone")), secs)
            page = await _page(b)
            return page if ok else \
                "error: Timed out waiting. Current page:\n" + page
        if name == "browser_press":
            await b.press(str(args["key"]))
            return await _page(b)
        if name == "browser_back":
            back = getattr(b, "back", None)
            info = await back() if back is not None else None
            if not info:
                return Fail("error: there is no earlier page in this tab to "
                            "go back to. Open the page you want with "
                            "browser_open.")
            if ax is not None:
                try:
                    await ax.settle(cap_ms=3000)
                except AxError:
                    pass
            return await _page(b, info)
        if name == "browser_dismiss":
            done = await b.dismiss()
            return ("Closed: " + ", ".join(done)) if done else \
                "Nothing to dismiss. If a pop-up is still showing, call browser_state and click its close button by number."
        if name == "browser_scroll":
            await b.scroll(str(args.get("direction") or "down"))
            return await _page(b)
        if name == "browser_upload":
            ok = await b.upload(str(args.get("selector", "")),
                                str(args["path"]))
            return "File attached." if ok else \
                "error: No file input found."
        if name == "browser_tabs":
            rows = await b.tabs(str(args.get("action") or "list"),
                                int(args.get("index", -1)),
                                str(args.get("url") or ""))
            return _wrap("\n".join(
                f"{r['index']}: {r['title'] or '(untitled)'} {r['url']}"
                + (" (current)" if r["current"] else "") for r in rows),
                "browser")
        if name == "browser_downloads":
            end = asyncio.get_event_loop().time() + min(
                float(args.get("seconds") or 0), 30)
            files = b.downloads()
            while not files and asyncio.get_event_loop().time() < end:
                await asyncio.sleep(0.5)
                files = b.downloads()
            return "\n".join(f"{n} ({sz} bytes)" for n, sz in files) \
                or "No downloads."
        if name == "browser_state":
            rows = await b.state()
            info = await b.info()
            return _wrap(f"{info['title']}\n{info['url']}\n\n"
                         + ("\n".join(rows) or "(nothing to click or type here)"),
                         info["url"])
        if name == "browser_links":
            rows = await b.links()
            return _wrap("\n".join(f"{t or '(no text)'} -> {u}" for t, u in rows)
                         or "(no links)", "browser")
        if name == "browser_reset":
            await b.reset()
            try:
                b._vault_filled = False
            except Exception:                    # noqa: BLE001
                pass
            return "browser session reset; a page opened now starts blank"
        if name == "browser_vault":
            return await _vault_tool(args, b)
        if name == "browser_screenshot":
            why = _screenshot_refusal(b)
            if why:
                return why
            os.makedirs(out_dir, exist_ok=True)
            fn = os.path.join(out_dir, f"shot-{os.urandom(3).hex()}.png")
            if ax is not None and not ax.broken:
                try:
                    await ax.screenshot(fn, bool(args.get("full")))
                except AxError:
                    await b.screenshot(fn, bool(args.get("full")))
            else:
                await b.screenshot(fn, bool(args.get("full")))
            return os.path.basename(fn)
        return f"error: Unknown browser tool: {name}"
    except BrowserError as e:
        return f"error: browser: {e}"
    except KeyError as e:
        return f"error: Missing argument: {e}"
    except Exception as e:  # keep the loop alive
        return f"error: browser: {type(e).__name__}"


def schema() -> list[str]:
    return []  # no tables


def register(app) -> None:
    """One-line hook for agent.py. Attaches a lazy Browser (nothing launches
    until the first browser tool call) and exposes the tool specs/handler."""
    cfg = getattr(app, "cfg", None)
    mode = getattr(cfg, "browser_backend", "auto") or "auto"
    bridge = getattr(cfg, "browser_bridge", "") or ""
    host, port = "127.0.0.1", 7789
    if bridge:
        h, _, p = bridge.rpartition(":")
        host, port = h or host, int(p or port)
        if mode == "auto":
            mode = "app"        # the app says where its bridge is: use it
    data_dir = getattr(cfg, "data_dir", "") or "."
    token_file = os.environ.get("STICK_ARC_TOKEN_FILE",
                                os.path.join(data_dir, "arc_token"))
    app.browser = AutoBrowser(
        AppBrowser(host=host, port=port, token_file=token_file),
        Browser(profile_dir=os.path.join(data_dir, "browser_profile"),
                profile_root=os.path.join(data_dir, "browser_profiles"),
                download_dir=os.path.join(data_dir, "downloads"),
                upload_roots=[os.path.join(data_dir, "files"),
                              os.path.join(data_dir, "downloads")]),
        mode)
    app.browser_tools = tools(app_only=(mode == "app"))

    def _run(name, args, out_dir="."):
        knob = int(getattr(cfg, "browser_contexts_max", 0) or 0)
        if contexts_budget(_mem_total_mb(), knob) == 0:
            # no safe RAM for a headless Chromium here (the Nano): a
            # launch would OOM every job on the box
            return ("error: no browser on this host - not enough RAM "
                    "for a safe headless Chromium (an idle one alone "
                    "takes ~230 MB). Do the job without page "
                    "interaction, or report it blocked naming the "
                    "missing browser.")
        return run(name, args, app.browser, out_dir)
    app.browser_run = _run
