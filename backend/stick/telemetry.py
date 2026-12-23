"""Traces out of the process: the events the log already records, as OTLP
spans, when he has pointed Stick at a collector.

Off unless telemetry.otlp_endpoint is set in his config: nothing is buffered,
nothing is posted, no span is built. With an endpoint set, every trace event
becomes one span - the same redacted fields the log line carries, as
attributes - and a turn's spans go out when the turn ends.

A collector that is down, slow or wrong never costs him a turn: the export
runs in its own task, a failed post keeps the spans for the next try instead
of raising, and the buffer is capped so a collector that never answers cannot
grow the process without bound.
"""
from __future__ import annotations

import os
import time
import uuid

CAP = 512            # spans held while a collector is unreachable
FLUSH_AT = 32        # spans: export once this many are waiting
_ATTR_MAX = 24       # attributes kept per span
_STR_MAX = 200       # characters kept of one string attribute

_buffer: list[dict] = []
_sent = 0
_dropped = 0
_tasks: set = set()

# The events of one message belong to one trace: a collector showing ten
# unrelated traces for one turn would be worse than no trace at all. A turn's
# events are emitted from more than one task (the front turn, its workers), so
# the id cannot live in a context var - each task would see its own empty
# copy. It is chosen from the event itself instead: the message id when the
# event carries one, the turn being handled when it does not.
_TRACE_STARTS = ("inbound", "handle_start")
_STICKY_S = 120.0        # how long an event with no message id still belongs
_SEEN_MAX = 200          # message ids remembered
_current = ""
_current_until = 0.0
_seen: dict = {}


def endpoint(cfg) -> str:
    """The collector's base URL, or "" when he has not set one."""
    try:
        return str(getattr(cfg, "telemetry_otlp_endpoint", "") or "").strip()
    except Exception:
        return ""


def enabled(cfg) -> bool:
    return bool(endpoint(cfg))


def reset() -> None:
    """Empty the buffer, the counters and the trace state: for tests, and for
    a config change."""
    global _sent, _dropped, _current, _current_until
    del _buffer[:]
    _sent = 0
    _dropped = 0
    _current = ""
    _current_until = 0.0
    _seen.clear()


def stats() -> dict:
    return {"buffered": len(_buffer), "sent": _sent, "dropped": _dropped}


def _value(v):
    """One OTLP AnyValue. A bool is a bool before it is a number."""
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, (int, float)):
        return {"doubleValue": float(v)}
    return {"stringValue": str(v)[:_STR_MAX]}


def _fresh(ts: float) -> str:
    global _current, _current_until
    _current = uuid.uuid4().hex
    _current_until = float(ts) + _STICKY_S
    return _current


def _trace_id(event: str, fields: dict, ts: float) -> str:
    """Which trace this event belongs to.

    A new message starts a new trace and is remembered against its id, so a
    later event about that message lands in the same trace even after another
    message has been handled. An event that names no message belongs to the
    turn being handled, and a turn that has been over for longer than the
    sticky window starts a fresh trace rather than borrowing an old one."""
    global _current, _current_until
    mid = fields.get("mid", fields.get("msg"))
    key = "" if mid is None else str(mid)
    if key and key in _seen:
        _current = _seen[key]
        _current_until = float(ts) + _STICKY_S
        return _current
    # a message id nobody has seen yet opens a trace; so does a start event
    # when no turn is open at all. Two start events for one message share
    # the trace the first one opened.
    if event in _TRACE_STARTS and (key or not _current):
        tid = _fresh(ts)
        if key:
            _seen[key] = tid
            while len(_seen) > _SEEN_MAX:
                _seen.pop(next(iter(_seen)))
        return tid
    if _current and float(ts) <= _current_until:
        return _current
    return _fresh(ts)


def _span(event: str, fields: dict, ts: float) -> dict:
    """One trace event as a zero-length span: a log line has a moment, not a
    duration, and pretending otherwise would put a made-up width on it."""
    nano = str(int(float(ts) * 1_000_000_000))
    attrs = [{"key": str(k)[:40], "value": _value(v)}
             for k, v in list((fields or {}).items())[:_ATTR_MAX]]
    return {"traceId": _trace_id(str(event), fields or {}, float(ts)),
            "spanId": uuid.uuid4().hex[:16],
            "name": str(event)[:120],
            "kind": 1,                      # SPAN_KIND_INTERNAL
            "startTimeUnixNano": nano,
            "endTimeUnixNano": nano,
            "attributes": attrs}


def payload(spans: list, cfg=None) -> dict:
    """The OTLP/HTTP JSON body for these spans."""
    attrs = [{"key": "service.name", "value": {"stringValue": "stick"}}]
    build = os.environ.get("SOLUS_BUILD", "")
    if build:
        attrs.append({"key": "service.version",
                      "value": {"stringValue": build}})
    return {"resourceSpans": [{
        "resource": {"attributes": attrs},
        "scopeSpans": [{"scope": {"name": "stick.trace", "version": "1"},
                        "spans": spans}]}]}


def note(cfg, event: str, fields: dict, ts: float | None = None) -> None:
    """Keep one trace event as a span, and export when it is worth doing.

    Called from the same place the log line is written, so a span exists for
    exactly the events the log has and for nothing else."""
    global _dropped
    if not enabled(cfg):
        return
    if not isinstance(fields, dict):
        fields = {}
    _buffer.append(_span(event, fields, ts or time.time()))
    if len(_buffer) > CAP:
        del _buffer[:len(_buffer) - CAP]
        _dropped += 1
    if str(event) == "turn_end" or len(_buffer) >= FLUSH_AT:
        schedule(cfg)


def schedule(cfg) -> None:
    """Export in the background. No loop, no export: the buffer waits."""
    try:
        import asyncio
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    t = loop.create_task(flush(cfg))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def flush(cfg) -> int:
    """Export what is buffered; returns how many spans went out."""
    global _sent
    if not enabled(cfg) or not _buffer:
        return 0
    spans = _buffer[:]
    del _buffer[:]
    if await _send(endpoint(cfg), payload(spans, cfg)):
        _sent += len(spans)
        return len(spans)
    _buffer[:0] = spans          # keep them for the next try, newest first
    del _buffer[CAP:]
    return 0


async def _send(url: str, body: dict) -> bool:
    """One POST to <endpoint>/v1/traces. A failure is a False, never a
    raise: the caller is a trace, and a trace never breaks what it traces."""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as c:
            r = await c.post(url.rstrip("/") + "/v1/traces", json=body,
                             headers={"Content-Type": "application/json"})
        return 200 <= int(r.status_code) < 300
    except Exception:
        return False
