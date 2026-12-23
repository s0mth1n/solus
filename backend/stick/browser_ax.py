"""Accessibility-tree page state and id-based actions for Stick's browser.

Lifted from browser-use (github.com/browser-use/browser-use, MIT), file
``browser_use/ax.py``: the layer its "ultrafast" mode drives. Print the page
as Chrome's accessibility tree, one id per control, then click or type that
id with an occlusion check, and wait on real events instead of a fixed sleep.

What is kept from the source, unchanged: the page probes (change detection
across same-origin iframes, visible-text folding, the point/hit test that
names whatever covers a target, native select and date handling, the
"navigated / page changed / no change" line), the AX-tree walk and its state
format, and the event-based settle.

What is adapted: the transport. Stick drives Chrome over its own asyncio CDP
client, so every call here is awaited with a deadline instead of going through
browser-harness's daemon; there is no Playwright and no second process. Ids
are Chrome backendNodeIds, the same ids ``browser_state`` prints and the same
ids every CDP DOM command takes.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from typing import Any

CDP_TIMEOUT_MS = 15_000   # one CDP call; a page that cannot answer in this is wedged
SCREENSHOT_TIMEOUT_S = 60.0
HIDDEN_CAPTURE_TRY_S = 10.0  # a hidden headless tab renders no frames on Linux

CONTROLS = set(
    'button link textbox searchbox combobox listbox option checkbox radio switch slider spinbutton tab menuitem '
    'menuitemcheckbox menuitemradio treeitem'.split(' ')
)
# Text inside these is one line; text across them is not joined.
BLOCKS = {'paragraph', 'listitem', 'row', 'LabelText'}
NATIVE_INPUTS = {'Date', 'DateTime', 'InputTime'}
CONTEXT_LOSS = re.compile(
    r'Execution context was destroyed|Cannot find context|Cannot find default execution context|'
    r'Inspected target navigated|Target closed|No frame'
)
SURROGATE = re.compile('[\ud800-\udfff]')  # lone halves of a cut emoji: Python's utf-8 refuses them

# Keys the model may press, as Chrome wants them: key name, virtual key code, and the text a char event carries.
KEYS = {
    'Enter': ('Enter', 13, '\r'), 'Tab': ('Tab', 9, None), 'Escape': ('Escape', 27, None),
    'Backspace': ('Backspace', 8, None), 'ArrowDown': ('ArrowDown', 40, None),
    'ArrowUp': ('ArrowUp', 38, None), 'ArrowLeft': ('ArrowLeft', 37, None),
    'ArrowRight': ('ArrowRight', 39, None), ' ': ('Space', 32, ' '),
    'PageDown': ('PageDown', 34, None), 'PageUp': ('PageUp', 33, None),
    'Home': ('Home', 36, None), 'End': ('End', 35, None),
}

# ---------- text helpers (from browser-use ax.py, unchanged) ----------
def norm(s: Any) -> str:
	"""Text as the page shows it: runs of the whitespace HTML collapses become one space. Non-breaking spaces (U+00A0,
	U+202F) inside the text stay: a user copying the text gets them, and exact-string answers need them. At the ends
	they go, as all whitespace does, so a '&nbsp;' spacer is no text."""
	if isinstance(s, bool):  # JavaScript String(true) is 'true'
		s = 'true' if s else 'false'
	return re.sub(r'[ \t\n\r\f﻿]+', ' ', '' if s is None else str(s)).strip()

def fold(s: str) -> str:
	"""For matching only, never printed: every whitespace run one space, lowercased, as VISIBLE_JS folds the page text."""
	return re.sub(r'[\s﻿]+', ' ', s).lower()

def clip(s: str, n: int) -> str:
	return f'{s[:n]}…' if len(s) > n else s

def quote(s: str) -> str:
	"""JSON.stringify of a string (it escapes lone surrogates as \\udXXX)."""
	return SURROGATE.sub(lambda m: f'\\u{ord(m.group()):04x}', json.dumps(s, ensure_ascii=False))

def well_formed(s: str) -> str:
	"""What console.log writes: lone surrogates become U+FFFD."""
	return SURROGATE.sub('\ufffd', s)

def val(o: Any) -> Any:
	"""n.role?.value, n.name?.value: the value of an AXValue, or None."""
	return o.get('value') if isinstance(o, dict) else None

def prop(n: dict, name: str) -> Any:
	return next(((p.get('value') or {}).get('value') for p in n.get('properties') or [] if p.get('name') == name), None)

def is_context_loss(e: BaseException) -> bool:
	return bool(CONTEXT_LOSS.search(str(e)))

def now() -> float:
	return time.monotonic() * 1000

# ---------- page probes (from browser-use ax.py, unchanged) ----------
PROBE_JS = r"""() => {
  const w = window;
  const watch = (win, counted) => {
    const doc = win.document;
    if (doc.__buWatched) return;
    doc.__buWatched = true;
    if (counted) {
      w.__buLast = performance.now();
      w.__buN++;
    }
    // A style change counts only as the first on its element in 200 ms: a menu shown via style.display is a
    // change, an animation loop goes quiet.
    const styled = new WeakMap();
    new MutationObserver((records) => {
      const now = performance.now();
      let real = false;
      for (const r of records) {
        // Writing an attribute's current value changes nothing (Google Flights rewrites a class every frame).
        if (r.attributeName && r.oldValue === r.target.getAttributeNS(r.attributeNamespace, r.attributeName)) continue;
        if (r.attributeName !== 'style') real = true;
        else if (now - (styled.get(r.target) ?? -1e9) > 200) real = true;
        if (r.attributeName === 'style') styled.set(r.target, now);
      }
      if (real) {
        w.__buLast = now;
        w.__buN++;
      }
    }).observe(doc, {subtree: true, childList: true, attributes: true, attributeOldValue: true, characterData: true});
    for (const type of ['input', 'change']) win.addEventListener(type, () => w.__buN++, true);
  };
  const first = !w.__buObs;
  if (first) {
    w.__buObs = true;
    w.__buLast = performance.now();
    w.__buN = 0;
    w.__buDoc = Math.random();
    watch(w, false);
  }
  const frames = (win) => {
    for (let i = 0; i < win.frames.length; i++) {
      let f;
      try {
        f = win.frames[i];
        if (!f.document) continue;
      } catch {
        continue; // cross-origin
      }
      watch(f, !first);
      frames(f);
    }
  };
  frames(w);
  return {
    idle: performance.now() - w.__buLast,
    ready: document.readyState,
    url: location.href,
    title: document.title,
    n: w.__buN,
    doc: w.__buDoc,
    files: !!document.querySelector('input[type=file]'),
  };
}"""

VISIBLE_JS = r"""() => {
  const out = [];
  const shown = new Map();
  const roots = [document];
  for (let i = 0; i < roots.length; i++) {
    const walk = document.createTreeWalker(roots[i], NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      if (n.nodeType === Node.ELEMENT_NODE) {
        if (n.shadowRoot) roots.push(n.shadowRoot);
        if (n.contentDocument) roots.push(n.contentDocument); // same-origin iframe
        continue;
      }
      let e = n.parentElement;
      if (!e || !n.textContent?.trim()) continue;
      // display:contents has no box, so checkVisibility is false; its text shows through the nearest boxed ancestor.
      while (e.parentElement && getComputedStyle(e).display === 'contents') e = e.parentElement;
      if (!shown.has(e)) shown.set(e, e.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}));
      if (shown.get(e)) out.push(n.textContent);
    }
  }
  return out.join(' ').replace(/\s+/g, ' ').toLowerCase();
}"""

POINT_JS = r"""function(editableCover) {
  const e = this.nodeType === Node.ELEMENT_NODE ? this : this.parentElement;
  if (!e || !e.isConnected) throw Error('Target detached');
  if (e.matches(':disabled') || e.closest('[inert]')) throw Error('Target disabled');
  if (e.matches('input[type=file]')) throw Error("File input: clicking opens the OS file chooser; upload with DOM.setFileInputFiles instead");
  if (!e.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})) throw Error('Target hidden');
  const r = e.getBoundingClientRect(), x = r.x + r.width/2, y = r.y + r.height/2;
  if (!r.width || !r.height || x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) throw Error('Target outside viewport');
  const hit = e.getRootNode().elementFromPoint(x, y);
  const textField = (n) => n && (['INPUT','TEXTAREA'].includes(n.tagName) || n.isContentEditable);
  const covered = !e.contains(hit) && !(hit && hit.contains(e) && getComputedStyle(hit).pointerEvents !== 'none' && hit.tagName === 'LABEL') && !(editableCover && textField(e) && textField(hit));
  // Inside same-origin iframes, add each frame's content-box offset to get top-level viewport coordinates.
  let px = x, py = y;
  for (let w = e.ownerDocument.defaultView; w && w.frameElement; w = w.parent) {
    const f = w.frameElement, fr = f.getBoundingClientRect(), cs = getComputedStyle(f);
    px += fr.x + f.clientLeft + parseFloat(cs.paddingLeft);
    py += fr.y + f.clientTop + parseFloat(cs.paddingTop);
  }
  return {x: px, y: py, covered};
}"""

CENTER_JS = "function(){const e=this.nodeType===1?this:this.parentElement;e.scrollIntoView({block:'center',inline:'center',behavior:'instant'});}"

KIND_JS = (
	"function(){const e=this.nodeType===1?this:this.parentElement;if(!e||!e.isConnected)throw Error('Target detached');"
	"if(e.matches(':disabled')||e.closest('[inert]'))throw Error('Target disabled');"
	"if(!e.checkVisibility({checkVisibilityCSS:true}))throw Error('Target hidden');"
	"return {tag:e.tagName,type:e.type||''};}"
)

SELECT_JS = r"""function(want){
  const n = s => String(s).replace(/\s+/g,' ').trim().toLowerCase(), opts = [...this.options].filter(o => !o.disabled);
  const pre = opts.filter(o => n(o.label).startsWith(n(want)));
  const o = opts.find(o => n(o.label) === n(want) || n(o.value) === n(want)) ?? (pre.length === 1 ? pre[0] : undefined);
  if (!o) throw Error((pre.length > 1 ? 'several options start with ' : 'no option ') + JSON.stringify(want) + '. Options: ' + (pre.length > 1 ? pre : opts).slice(0, 40).map(o => o.label).join(' | '));
  this.value = o.value;
  this.dispatchEvent(new Event('input',{bubbles:true})); this.dispatchEvent(new Event('change',{bubbles:true}));
  return o.label;
}"""

DATE_JS = (
	"function(v){const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set,old=this.value;"
	"s.call(this,v);if(this.value!==v){s.call(this,old);throw Error('Invalid native date/time value; use its ISO format');}"
	"this.dispatchEvent(new Event('input',{bubbles:true}));this.dispatchEvent(new Event('change',{bubbles:true}));}"
)

MOVED_JS = (
	'function(){const e=this.nodeType===1?this:this.parentElement;let a=document.activeElement;'
	'while(a&&a.shadowRoot&&a.shadowRoot.activeElement)a=a.shadowRoot.activeElement;'
	"return !!a&&a!==e&&!e.contains(a)&&(['INPUT','TEXTAREA'].includes(a.tagName)||a.isContentEditable);}"
)

ACTIVE_VALUE_JS = r"""() => {
  let a = document.activeElement;
  while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
  return a ? (a.isContentEditable ? a.innerText : (a.value ?? '')) : '';
}"""

VALUE_JS = "function(){const e=this.nodeType===1?this:this.parentElement;return e.isContentEditable?e.innerText:(e.value??'');}"


class AxError(Exception):
    """A page action that failed. The message is written for the model."""


class AxTimeout(AxError):
    """Chrome did not answer in time: the page is wedged, gone, or blocked by a dialog."""


class AxPage:
    """The page as Chrome's accessibility tree, and actions by node id.

    One instance per browser session; ids are Chrome backendNodeIds, so they
    survive re-renders and work in every CDP DOM command."""

    def __init__(self, browser):
        self.b = browser
        self._cdp_ref = None
        self.inflight: dict[str, float] = {}     # requestId -> started (ms)
        self.frames: dict[str, str] = {}         # requestId -> frameId
        self.remote: set[str] = set()            # frames that moved to another process
        self.last_net = 0.0
        self.nav_errors: dict[str, str] = {}
        self.last: dict[int, tuple[str, str]] = {}
        self._dialogs_seen = 0
        self.acted = False
        self.acted_at = 0.0
        self._ctx_loss = False
        self._net_on = False
        self.failures = 0     # state() failures in a row
        self.broken = False   # this Chrome has no usable accessibility tree: use the older path

    # ---------- transport ----------

    async def _call(self, method: str, params: dict | None = None,
                    timeout: float = CDP_TIMEOUT_MS / 1000) -> dict:
        cdp = getattr(self.b, "_cdp", None)
        if cdp is None or cdp.ws.closed:
            raise AxError("no page is open")
        if cdp is not self._cdp_ref:
            self._wire(cdp)
        try:
            return await cdp.call(method, params or {}, timeout=timeout)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            msg = str(e) or type(e).__name__
            self._ctx_loss = bool(CONTEXT_LOSS.search(msg))
            if "timed out" in msg:
                raise AxTimeout(f"{method.split('.')[-1]} timed out after "
                                f"{timeout:.0f}s") from None
            raise AxError(msg) from None

    def _wire(self, cdp) -> None:
        """Watch this session's network and frames, without stealing the
        handlers the browser already installed (dialogs, the download gate)."""
        self._cdp_ref = cdp
        self.inflight.clear()
        self.frames.clear()
        self.remote.clear()
        self.nav_errors.clear()
        self.last_net = 0.0
        prev = dict(cdp.handlers)

        def chain(method, fn):
            old = prev.get(method)

            def handler(p, _old=old, _fn=fn):
                try:
                    _fn(p)
                except Exception:
                    pass
                if _old:
                    try:
                        _old(p)
                    except Exception:
                        pass
            cdp.handlers[method] = handler

        chain("Network.requestWillBeSent", self._on_request)
        chain("Network.loadingFinished", self._on_loaded)
        chain("Network.loadingFailed", self._on_failed)
        chain("Page.frameDetached", self._on_detached)
        chain("Page.frameAttached", self._on_attached)
        self._net_on = False

    async def _enable_network(self) -> None:
        if self._net_on:
            return
        try:
            await self._call("Network.enable", {"maxTotalBufferSize": 100_000_000},
                             timeout=5)
            self._net_on = True
        except AxError:
            pass  # no network events: settle falls back to the DOM probe alone

    # ---------- events (called by the CDP pump) ----------

    def _on_request(self, p: dict) -> None:
        self.last_net = now()
        if p.get("type") in ("WebSocket", "EventSource", "Media", "Ping", "Manifest"):
            return
        if p.get("loaderId") == "":
            return  # a worker's script: it finishes on the worker's target, or never
        rid, fid = p.get("requestId"), p.get("frameId") or ""
        if not rid or fid in self.remote:
            return
        self.inflight[rid] = now()
        self.frames[rid] = fid

    def _on_loaded(self, p: dict) -> None:
        self.last_net = now()
        rid = p.get("requestId")
        self.inflight.pop(rid, None)
        self.frames.pop(rid, None)

    def _on_failed(self, p: dict) -> None:
        self.last_net = now()
        rid = p.get("requestId")
        self.inflight.pop(rid, None)
        self.frames.pop(rid, None)
        if p.get("type") == "Document" and p.get("errorText"):
            self.nav_errors["last"] = str(p["errorText"])

    def _on_detached(self, p: dict) -> None:
        # an out-of-process iframe's requests finish on its own target: stop waiting for them
        if p.get("reason") != "swap":
            return
        fid = p.get("frameId")
        self.remote.add(fid)
        for rid in [r for r, f in self.frames.items() if f == fid]:
            self.inflight.pop(rid, None)
            self.frames.pop(rid, None)

    def _on_attached(self, p: dict) -> None:
        self.remote.discard(p.get("frameId"))

    def _flush_dialogs(self) -> str:
        """Dialog text the browser accepted since the last call (it accepts
        them itself, so a confirm never freezes the page)."""
        got = getattr(self.b, "dialogs", [])
        new = got[self._dialogs_seen:]
        self._dialogs_seen = len(got)
        return "".join(f"\n[dialog] {str(d).strip()}" for d in new if str(d).strip())

    # ---------- page probes ----------

    async def _eval(self, fn: str):
        r = await self._call("Runtime.evaluate", {
            "expression": f"({fn})()", "returnByValue": True,
            "awaitPromise": True, "userGesture": True})
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            msg = (d.get("exception") or {}).get("description") or d.get("text") \
                or "page script failed"
            raise AxError(str(msg).split("\n    at ")[0])
        return (r.get("result") or {}).get("value")

    async def _probe(self) -> dict:
        p = await self._eval(PROBE_JS)
        if not isinstance(p, dict) or "ready" not in p:
            raise AxError("the page did not answer the state probe")
        return p

    async def _info(self) -> dict:
        i = await self._eval("() => ({url: location.href, title: document.title})")
        if not isinstance(i, dict):
            raise AxError("the page did not answer")
        return i

    async def _visible_text(self) -> str:
        return await self._eval(VISIBLE_JS) or ""

    def _pending(self) -> int:
        # a request older than 1.5 s is a long poll or analytics, not the action's own load
        return sum(now() - t < 1500 for t in self.inflight.values())

    async def settle(self, cap_ms: float = 800, quiet_ms: float = 80,
                     since: float = 0.0) -> dict:
        """Wait on events, never a fixed sleep: the document parsed, no fresh
        request in flight, and no DOM mutation for quiet_ms. Bounded by cap_ms.
        A navigation gets at least 3 s. Returns {why, pending, ms, probe}."""
        await self._enable_network()
        cap, quiet, start = cap_ms, quiet_ms, now()
        limit, probe = cap, None
        while now() - start < limit:
            try:
                probe = await self._probe()
                if probe.get("ready") == "loading":
                    limit = max(cap, 3000)
                probe["idle"] = min(float(probe.get("idle") or 0),
                                    now() - (since or start))
                net_quiet = (now() - self.last_net) >= quiet or not self._net_on
                if probe["ready"] != "loading" and probe["idle"] >= quiet \
                        and net_quiet and not self._pending():
                    return {"why": "quiet", "pending": 0, "ms": now() - start,
                            "probe": probe}
            except AxError:
                # a navigation in progress loses the execution context: wait for
                # the new document. Any other failure ends the wait, not the action.
                if not self._ctx_loss:
                    return {"why": "error", "pending": self._pending(),
                            "ms": now() - start, "probe": probe}
                probe = None
            wait_ms = 40
            if probe and probe.get("ready") != "loading":
                wait_ms = max(20, quiet - float(probe.get("idle") or 0))
            await asyncio.sleep(wait_ms / 1000)
            while probe and float(probe.get("idle") or 0) >= quiet \
                    and self._pending() and now() - start < limit:
                await asyncio.sleep(0.02)
        return {"why": "cap", "pending": self._pending(), "ms": now() - start,
                "probe": probe}

    async def _capture(self) -> list[dict]:
        """AX trees of the main frame and of every same-process child frame
        (a frame that refuses is skipped, not fatal)."""
        for attempt in range(21):
            try:
                nodes = (await self._call("Accessibility.getFullAXTree")).get("nodes") or []
                children: list[tuple[str, str]] = []

                def walk(tree: dict) -> None:
                    for child in tree.get("childFrames") or []:
                        children.append((child["frame"].get("url", ""),
                                         child["frame"]["id"]))
                        walk(child)

                walk((await self._call("Page.getFrameTree"))["frameTree"])
                frames = [{"url": "", "nodes": nodes}]
                for url, fid in children:
                    try:
                        fr = await self._call("Accessibility.getFullAXTree",
                                              {"frameId": fid})
                        frames.append({"url": url, "nodes": fr.get("nodes") or []})
                    except AxError:
                        frames.append({"url": url, "nodes": []})
                return frames
            except AxError as e:
                if attempt >= 20 or not CONTEXT_LOSS.search(str(e)):
                    raise
                await asyncio.sleep(0.05)
        raise AxError("could not read the page")

    async def _file_inputs(self) -> list[dict]:
        root = (await self._call("DOM.getDocument", {"depth": 0}))["root"]
        ids = (await self._call("DOM.querySelectorAll", {
            "nodeId": root["nodeId"],
            "selector": "input[type=file]"})).get("nodeIds") or []
        out = []
        for i in ids:
            try:
                out.append((await self._call("DOM.describeNode", {"nodeId": i}))["node"])
            except AxError:
                pass
        return out

    async def state(self, max_chars: int = 12000, max_lines: int = 3000) -> str:
        """The page as one list in page order: [id] role "name" = value."""
        since = self.acted_at if self.acted else 0.0
        self.acted = False
        settled = await self.settle(cap_ms=3000, since=since)
        probe = settled.get("probe")
        frames, visible, files = await asyncio.gather(
            self._capture(),
            self._visible_text(),
            self._file_inputs(),
            return_exceptions=True)
        if isinstance(frames, BaseException):
            raise AxError(str(frames))
        visible = "" if isinstance(visible, BaseException) else visible
        files = [] if isinstance(files, BaseException) else files
        info = probe or await self._info()
        previous, self.last = self.last, {}
        lines: list[str] = []
        text: list[str] = []

        def flush() -> None:
            if text:
                lines.append(" ".join(text))
                text.clear()

        for frame in frames:
            by_id = {n["nodeId"]: n for n in frame["nodes"]}
            start = len(lines)

            def walk(n: dict | None, inside: str) -> None:
                if not n:
                    return
                role = val(n.get("role"))
                role = "" if role is None else str(role)
                name = norm(val(n.get("name")))
                kids = n.get("childIds") or []
                if n.get("ignored"):
                    for c in kids:
                        walk(by_id.get(c), inside)
                    return
                if role == "StaticText":
                    t = fold(name)
                    if t and t not in inside and (not visible or t in visible):
                        text.append(name)
                    return
                if role == "heading" and name:
                    flush()
                    lines.append(f"## {name}")
                    for c in kids:
                        walk(by_id.get(c), fold(name))
                    return
                nid = n.get("backendDOMNodeId")
                # Focusable wrappers (tabindex=-1 dialogs, <main>) are only
                # controls when they carry a name, a value or editing.
                focusable = (prop(n, "focusable") and role != "RootWebArea"
                             and (name or val(n.get("value")) or prop(n, "editable")))
                if not nid or not (role in CONTROLS or focusable):
                    if role not in BLOCKS:
                        for c in kids:
                            walk(by_id.get(c), inside)
                        return
                    flush()
                    for c in kids:
                        walk(by_id.get(c), inside)
                    return flush()
                flush()
                if lines and lines[-1].lower() == name.lower():
                    lines.pop()  # its label, printed as its name
                value = norm(val(n.get("value")))
                checked, expanded = prop(n, "checked"), prop(n, "expanded")
                states = [s for s in [
                    "" if checked is None else "unchecked" if checked == "false" else "checked",
                    "" if expanded is None else "expanded" if expanded else "collapsed",
                    "selected" if prop(n, "selected") else "",
                    # Chrome flags aria-disabled too; only native disabled stops input
                    "disabled" if prop(n, "disabled") and not prop(n, "focusable") else "",
                    "focused" if prop(n, "focused") else "",
                ] if s]
                # A native <select> keeps its options in a popup child: summarize them
                popup = next((c for c in map(by_id.get, kids)
                              if c and val(c.get("role")) == "MenuListPopup"), None)
                options: list[str] = []

                def collect(c: dict | None) -> None:
                    if not c:
                        return
                    if val(c.get("role")) == "option":
                        options.append(norm(val(c.get("name"))))
                    else:
                        for k in c.get("childIds") or []:
                            collect(by_id.get(k))

                collect(popup)
                shown = ("select" if popup else "file" if role == "button" and value
                         else "textbox" if role == "generic" and prop(n, "editable")
                         else role)
                self.last[nid] = (shown, name)
                more = f" | ... {len(options) - 5} more" if len(options) > 5 else ""
                lines.append(
                    ("*" if previous and nid not in previous else "")
                    + f"[{nid}] {shown}"
                    + (f' "{clip(name, 150)}"' if name else "")
                    + (f" = {quote(clip(value, 100))}" if value else "")
                    + (" " + " ".join(states) if states else "")
                    + ("  options: " + " | ".join(options[:5]) + more if options else ""))
                if popup or role in NATIVE_INPUTS:
                    return  # their children are the browser's own widget parts
                inside = fold(f"{inside} {clip(name, 150)} {value}")
                for c in kids:
                    walk(by_id.get(c), inside)
                flush()

            walk(frame["nodes"][0] if frame["nodes"] else None, "")
            flush()
            if frame["url"] and len(lines) > start:
                lines.insert(start, f"--- frame {frame['url']} ---")
        # A styled uploader hides its file input, which drops it from the AX
        # tree; its id still works for uploads.
        hidden = []
        for f in files:
            nid = f.get("backendNodeId")
            if not nid or nid in self.last:
                continue
            attrs = f.get("attributes") or []

            def at(k: str, _a=attrs) -> str | None:
                return next((_a[i] for i in range(1, len(_a), 2) if _a[i - 1] == k), None)

            name = next((v for v in (at("aria-label"), at("name"), at("id"))
                         if v is not None), "")
            self.last[nid] = ("file", name)
            hidden.append(f'[{nid}] file "{name}" (hidden)')
        lines[:0] = hidden
        if len(lines) > max_lines:
            lines = lines[:max_lines] + [f"... {len(lines) - max_lines} more lines"]
        body = "\n".join(lines)
        budget = max_chars - 200
        if len(body) > budget:
            head = body[:int(budget * 0.8)]
            tail = body[-int(budget * 0.2):]
            cut = head.rfind("\n")
            head = head[:cut] if cut > 0 else head
            cut = tail.find("\n")
            tail = tail[cut + 1:] if cut > 0 else tail
            body = (head + "\n... the middle of the page is cut here "
                    "(browser_scroll or browser_state again)\n" + tail)
        if not lines:
            body = ("(nothing in the accessibility tree: the page is blank, or a "
                    "popup, often in a cross-origin iframe, hides it; take a "
                    "browser_screenshot to see it)")
        pending = settled.get("pending") or 0
        header = (f"{info.get('title') or ''}\n{info.get('url') or ''}"
                  + (f" (loading: {pending})" if pending else "")
                  + self._flush_dialogs())
        return f"{header}\n\n{body}"

    # ---------- actions ----------

    async def _on_node(self, nid: int, fn: str, argument=None):
        obj = (await self._call("DOM.resolveNode", {"backendNodeId": int(nid)}))["object"]
        if not obj.get("objectId"):
            raise AxError("the element is gone from the page")
        try:
            r = await self._call("Runtime.callFunctionOn", {
                "objectId": obj["objectId"], "functionDeclaration": fn,
                "arguments": [{} if argument is None else {"value": argument}],
                "returnByValue": True, "awaitPromise": True})
            if r.get("exceptionDetails"):
                d = (r["exceptionDetails"].get("exception") or {}).get("description")
                raise AxError(("the element could not be used" if d is None
                               else d).split("\n    at ")[0])
            return (r.get("result") or {}).get("value")
        finally:
            try:
                await self._call("Runtime.releaseObject",
                                 {"objectId": obj["objectId"]}, timeout=5)
            except AxError:
                pass

    def _describe(self, nid: int) -> str:
        n = self.last.get(nid)
        if not n:
            return f"[{nid}]"
        return f"[{nid}] {n[0]}" + (f' "{clip(n[1], 60)}"' if n[1] else "")

    async def _point(self, nid: int, editable_cover: bool = False) -> dict:
        """Scroll into view and return a clickable, unobstructed centre point,
        or raise with a precise reason (hidden, disabled, covered by X)."""
        try:
            await self._call("DOM.scrollIntoViewIfNeeded", {"backendNodeId": int(nid)})
        except AxError:
            pass
        p = await self._on_node(nid, POINT_JS, editable_cover)
        if not p["covered"]:
            return p
        # A fixed header or footer over a target near the viewport edge: the
        # target counts as visible, so scrollIntoViewIfNeeded leaves it there.
        try:
            await self._on_node(nid, CENTER_JS)
            p = await self._on_node(nid, POINT_JS, editable_cover)
        except AxError:
            pass
        if not p["covered"]:
            return p
        try:
            hit = await self._call("DOM.getNodeForLocation", {
                "x": math.floor(p["x"] + 0.5), "y": math.floor(p["y"] + 0.5)})
        except AxError:
            hit = None
        try:
            tree = await self._call("Accessibility.getPartialAXTree",
                                    {"backendNodeId": hit["backendNodeId"]}) if hit else None
        except AxError:
            tree = None
        nodes = (tree or {}).get("nodes") or []
        by_id = {a["nodeId"]: a for a in nodes}
        top = next((a for a in nodes
                    if hit and a.get("backendDOMNodeId") == hit.get("backendNodeId")), None)
        n = top
        while (n and val(n.get("role")) != "RootWebArea"
               and (n.get("ignored")
                    or not (norm(val(n.get("name"))) or "dialog" in str(val(n.get("role")))))):
            n = by_id.get(n["parentId"]) if n.get("parentId") else None

        def text(x: dict | None) -> str:
            x = x or {}
            first = next((c for c in map(by_id.get, x.get("childIds") or [])
                          if c and val(c.get("role")) == "StaticText"), {})
            return norm(val(x.get("name"))) or norm(val(first.get("name")))

        if not n or val(n.get("role")) == "RootWebArea":
            n = top

        def from_dom(attrs: list, tag: str) -> str:
            """What to call an element the tree gives no name for.

            A consent banner is a div: no role, no text, nothing to read out.
            The old sentence said `covered by [9] generic ""`, which tells him
            nothing about what is in the way. Its id, class or tag name is
            already in the DOM, so the sentence names one of those instead.
            """
            d = dict(zip(attrs[0::2], attrs[1::2])) if attrs else {}
            for k in ("aria-label", "title", "alt", "placeholder", "name",
                      "id"):
                if d.get(k):
                    return f"{k}={clip(d[k], 40)}"
            if d.get("class"):
                return f"class={clip(str(d['class']).split()[0], 40)}"
            return (tag or "element").lower()

        named = clip(text(n), 60) if n else ""
        role = val(n.get("role")) if n else ""
        if n and not named:
            try:
                info = await self._call("DOM.describeNode",
                                        {"backendNodeId": int(n["backendDOMNodeId"])})
                node = (info or {}).get("node") or {}
                named = from_dom(node.get("attributes") or [],
                                 str(node.get("nodeName") or ""))
            except (AxError, KeyError, TypeError, ValueError):
                named = ""
        # A NUMBER HE CANNOT FIND IS WORSE THAN NO NUMBER (12-18). The state
        # numbers a control by the same id this line would print, so the
        # number is useful exactly when the element was IN the state - and a
        # consent banner is a div, which the state never lists. Printing its
        # id anyway gave him `covered by [9] generic (id=consent)` with no [9]
        # anywhere on the page he was looking at.
        shown = (n.get("backendDOMNodeId") in self.last) if n else False
        at = f'[{n.get("backendDOMNodeId")}] ' if shown else ""
        if n and named and named.startswith(("id=", "class=", "aria-label=",
                                            "title=", "alt=", "placeholder=",
                                            "name=")):
            who = f"{at}{role} ({named})"
        elif n and named:
            who = f'{at}{role} "{named}"'
        elif n:
            who = f"{at}{role}"
        elif hit and hit.get("backendNodeId") in self.last:
            who = f'[{hit["backendNodeId"]}]'
        else:
            who = "another element"
        raise AxError(f"covered by {who}; nothing was clicked")

    async def _click_at(self, x: float, y: float) -> None:
        """Press and release at a point. No mouseMoved: a background tab in
        headless Chrome answers it only after seconds, and the press moves the
        pointer anyway."""
        if not all(math.isfinite(v) for v in (x, y)):
            raise AxError("bad click point")
        for typ in ("mousePressed", "mouseReleased"):
            await self._call("Input.dispatchMouseEvent", {
                "type": typ, "x": x, "y": y, "button": "left", "clickCount": 1})

    async def _change(self, before: dict | None, after: dict | None = None) -> str:
        if after is None:
            try:
                after = await self._probe()
            except AxError:
                after = None
        if not before or not after:
            return "page changed"
        if after.get("doc") != before.get("doc") or after.get("url") != before.get("url"):
            failed = self.nav_errors.get("last") if str(after.get("url", "")).startswith(
                "chrome-error:") else None
            return f"navigated to {after.get('url')}" + (f" ({failed})" if failed else "")
        return "page changed" if after.get("n") != before.get("n") else "no change"

    async def _act(self, op: str, nid: int, body) -> str:
        """Run one action on a node and say what it did: navigated to <url> /
        page changed / no change."""
        self.acted = True
        self.acted_at = 0.0
        try:
            before = await self._probe()
        except AxError:
            before = None
        try:
            detail = await body()
        except AxError as e:
            raise AxError(f"{op} {self._describe(nid)} failed: {e}") from None
        self.acted_at = now()
        settled = await self.settle()
        line = (f"[ok] {op} {self._describe(nid)}{detail} -> "
                f"{await self._change(before, settled.get('probe'))}"
                f"{self._flush_dialogs()}")
        return well_formed(line)

    async def click(self, nid: int) -> str:
        async def body() -> str:
            p = await self._point(nid)
            await self._click_at(p["x"], p["y"])
            return ""

        return await self._act("click", nid, body)

    async def type(self, nid: int, text: str, enter: bool = False) -> str:
        if not isinstance(text, str):
            raise AxError("type needs text")

        async def body() -> str:
            kind = await self._on_node(nid, KIND_JS)
            tag = (kind or {}).get("tag")
            if tag == "SELECT":
                return f" = {quote(str(await self._on_node(nid, SELECT_JS, text)))}"
            if tag == "INPUT" and (kind or {}).get("type") in (
                    "date", "time", "datetime-local", "month", "week"):
                await self._on_node(nid, DATE_JS, text)
                return f" = {quote(text)}"
            p = await self._point(nid, True)
            await self._click_at(p["x"], p["y"])
            # A combobox often moves focus to its own overlay input on click:
            # type there, not into the hidden original.
            try:
                moved = bool(await self._on_node(nid, MOVED_JS))
            except AxError:
                moved = False
            if not moved:
                try:
                    await self._call("DOM.focus", {"backendNodeId": int(nid)})
                except AxError:
                    pass
            sel = {"key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65, "modifiers": 2}
            await self._call("Input.dispatchKeyEvent", {
                "type": "rawKeyDown", **sel, "commands": ["selectAll"]})
            await self._call("Input.dispatchKeyEvent", {"type": "keyUp", **sel})
            if text == "":
                await self._key("Backspace", 8)
            else:
                # Datepickers and autocompletes react to key events, which
                # insertText never sends: the last character goes as a key.
                *chars, last = text
                if chars:
                    await self._call("Input.insertText", {"text": "".join(chars)})
                await self._call("Input.dispatchKeyEvent",
                                 {"type": "keyDown", "key": last, "text": last})
                await self._call("Input.dispatchKeyEvent",
                                 {"type": "keyUp", "key": last})
            try:
                actual = (await self._eval(ACTIVE_VALUE_JS) if moved
                          else await self._on_node(nid, VALUE_JS))
            except AxError:
                actual = None
            if enter:
                await self._key("Enter", 13, "\r")
            # A password never reaches the action line: it would land in the
            # trace, the logs and the next prompt.
            secret = tag == "INPUT" and (kind or {}).get("type") == "password"

            def shown(v) -> str:
                return f"<{len(v)} characters, hidden>" if secret else quote(clip(v, 60))

            return (f" = {shown(text)}"
                    + (" (into the focused overlay input)" if moved else "")
                    + (f" (field now shows {shown(actual)})"
                       if actual is not None and actual != text else "")
                    + (" +Enter" if enter else ""))

        return await self._act("type", nid, body)

    async def _key(self, key: str, key_code: int, text: str | None = None) -> None:
        k = {"key": key, "code": key, "windowsVirtualKeyCode": key_code,
             "nativeVirtualKeyCode": key_code}
        await self._call("Input.dispatchKeyEvent", {"type": "rawKeyDown", **k})
        if text:
            await self._call("Input.dispatchKeyEvent",
                             {"type": "char", **k, "text": text, "unmodifiedText": text})
        await self._call("Input.dispatchKeyEvent", {"type": "keyUp", **k})

    async def press(self, key: str) -> str:
        """One key on the focused element, as a person's key event."""
        spec = KEYS.get(str(key or "").strip().title() if len(str(key or "")) > 1
                        else str(key))
        if not spec:
            spec = KEYS.get(str(key or ""))
        if not spec:
            raise AxError(f"unsupported key: {key}")
        before = None
        try:
            before = await self._probe()
        except AxError:
            pass
        await self._key(*spec)
        self.acted, self.acted_at = True, now()
        settled = await self.settle()
        return well_formed(f"[ok] press {spec[0]} -> "
                           f"{await self._change(before, settled.get('probe'))}"
                           f"{self._flush_dialogs()}")

    async def selector_for(self, nid: int) -> str:
        """A CSS selector for an id printed by state(), for the form filler
        (which works on selectors). Empty when the element has no stable name."""
        try:
            node = (await self._call("DOM.describeNode", {
                "backendNodeId": int(nid), "depth": 0})).get("node") or {}
        except AxError:
            return ""
        attrs = node.get("attributes") or []
        pairs = dict(zip(attrs[0::2], attrs[1::2]))
        tag = node.get("localName") or "*"
        if pairs.get("id"):
            return "#" + re.sub(r'([^\w-])', r'\\\1', pairs["id"])
        if pairs.get("name"):
            return f'{tag}[name="{pairs["name"]}"]'
        return ""

    async def screenshot(self, path: str, full: bool = False) -> str:
        """Page.captureScreenshot with the source's hidden-tab fallback: on
        Linux a hidden headless tab renders no frames, so its capture hangs.
        A short first try, then make the tab visible and capture again."""
        params = {"format": "png"}
        if full:
            params["captureBeyondViewport"] = True
        hidden = False
        try:
            hidden = (await self._eval("() => document.visibilityState")) == "hidden"
        except AxError:
            pass
        if hidden:
            try:
                data = await self._shot(params, HIDDEN_CAPTURE_TRY_S)
            except AxTimeout:
                try:
                    await self._call("Target.activateTarget",
                                     {"targetId": getattr(self.b, "_target_id", "")},
                                     timeout=5)
                except AxError:
                    pass
                data = await self._shot(params, SCREENSHOT_TIMEOUT_S)
        else:
            data = await self._shot(params, SCREENSHOT_TIMEOUT_S)
        import base64 as _b64
        raw = _b64.b64decode(data or "")
        if not raw:
            raise AxError("empty screenshot")
        with open(path, "wb") as f:
            f.write(raw)
        return path

    async def _shot(self, params: dict, timeout: float) -> str:
        res = await self._call("Page.captureScreenshot", params, timeout=timeout)
        return res.get("data") or ""
