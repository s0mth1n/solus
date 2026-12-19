"""His home-automation hub (row 81): lights, plugs, sensors, a thermostat,
reached through one HTTP API behind a token. The shape is Home Assistant's
REST API (GET /api/states/<entity>, POST /api/services/<domain>/<service>),
because that is the hub most homes that have one run.

OFF BY DEFAULT, and nothing is guessed. With no base URL, no token env var
or no configured entity, configured() is False and the tools are not offered
anywhere: tools.tool_allowed refuses the whole "home" group, so the schema
never carries them and the door never runs them. A tool that can only fail is
worse than no tool.

THE CONFIGURED LIST IS THE WHOLE REACH. No discovery: the entities a tool can
touch are the ones in config (home.entities), so a device added to the hub
does not appear in the agent's reach by itself. A name or id that is not on
the list is refused before anything is sent.

READS ARE SEPARATE FROM WRITES, and every write asks him first. home_state
and home_devices read. home_turn_on, home_turn_off and home_set_temperature
act in the physical world, so each one puts a card in front of him naming the
device and the change, and nothing is sent to the hub until he says yes. The
card is asked here, inside the tool, so every path that reaches the tool (the
front, a worker, a replayed step) meets the same card; with no way to ask, a
write is refused.

A DEVICE THAT IS DOWN IS A SENTENCE. One attempt, a short timeout, no retry
loop: a failed call becomes a sentence for the model and a trace line for the
log, and the hub is left alone for a cool-down so a model that keeps asking
does not turn one dead device into a storm of requests.
"""
from __future__ import annotations

import math
import os
import re
import time

import httpx

#: one attempt, this long, then a sentence
TIMEOUT_S = 8.0
#: after a failed call the hub is not contacted again for this long
COOLDOWN_S = 60.0
#: base url -> monotonic time before which it is not contacted again
_DOWN: dict[str, float] = {}
#: tests put an httpx.MockTransport here; nothing else sets it
_TRANSPORT = None

READ_TOOLS = ("home_devices", "home_state")
WRITE_TOOLS = ("home_turn_on", "home_turn_off", "home_set_temperature")

_ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
# what turn_on / turn_off can act on in Home Assistant's service list
_SWITCHABLE = frozenset({"light", "switch", "fan", "input_boolean",
                         "climate", "humidifier", "media_player"})

# a turn that could be about his house: a device word, or a configured name
_HOME_WORDS = re.compile(
    r"\b(lights?|lamps?|plugs?|switch(?:es)?|sockets?|thermostats?|heater|"
    r"heating|fans?|ac|a/c|air ?con\w*|sensors?|temperature|humidity|"
    r"devices?|smart home|home assistant|turn (?:on|off)|switch (?:on|off))\b",
    re.I)


def entities(cfg) -> dict:
    """entity_id -> the name he gave it, from config only. A malformed entry
    is skipped rather than guessed at."""
    out: dict = {}
    for item in list(getattr(cfg, "home_entities", None) or []):
        if isinstance(item, dict):
            eid = str(item.get("id") or item.get("entity_id") or "")
            name = str(item.get("name") or "")
        else:
            eid, name = str(item or ""), ""
        eid = eid.strip().lower()
        if not _ENTITY_ID.match(eid):
            continue
        out[eid] = (name.strip() or eid.split(".", 1)[1].replace("_", " "))
    return out


def configured(cfg) -> bool:
    """True only with a base URL, a token env var and at least one entity.
    Everything else is off: the tools are not offered."""
    if cfg is None:
        return False
    return bool(str(getattr(cfg, "home_base_url", "") or "").strip()
                and str(getattr(cfg, "home_token_env", "") or "").strip()
                and entities(cfg))


def asks_about_home(text: str, cfg) -> bool:
    """Whether a chat turn could be about his house: a device word, or the
    name of one of his configured devices."""
    t = str(text or "")
    if not t or not configured(cfg):
        return False
    if _HOME_WORDS.search(t):
        return True
    low = t.lower()
    return any(n.lower() in low or e in low
               for e, n in entities(cfg).items())


def resolve(cfg, raw) -> str | None:
    """The configured entity id that `raw` names (its id or the name he gave
    it), or None. Nothing outside the configured list resolves."""
    want = " ".join(str(raw or "").split()).lower()
    if not want:
        return None
    ents = entities(cfg)
    if want in ents:
        return want
    for eid, name in ents.items():
        if name.lower() == want:
            return eid
    return None


def _trace(ctx, app, event: str, **kw) -> None:
    for obj in (app, ctx):
        fn = getattr(obj, "trace", None)
        if fn is None:
            continue
        try:
            fn(event, **kw)
        except Exception:          # noqa: BLE001 - a trace never blocks it
            pass
        return


def _cfg_of(ctx, app):
    return getattr(app, "cfg", None) or getattr(ctx, "cfg", None)


def _not_configured() -> str:
    return ("error: no home hub is configured on this box (home.base_url, "
            "home.token_env and home.entities in config), so nothing was "
            "contacted and nothing changed.")


def _unknown(cfg, raw) -> str:
    names = ", ".join(f"{n} ({e})" for e, n in entities(cfg).items())
    return (f"refused: {str(raw)[:60]!r} is not one of the devices he "
            f"configured, so nothing was contacted. The devices are: {names}. "
            "A device has to be added to home.entities in config before it "
            "can be reached.")


async def _request(cfg, method: str, path: str, ctx, app, label: str,
                   body: dict | None = None):
    """One call to the hub. Returns (data, None) or (None, sentence). Never
    raises into the turn, never retries."""
    from . import netpolicy
    base = str(getattr(cfg, "home_base_url", "") or "").strip().rstrip("/")
    why = netpolicy.blocked(base)
    if why:
        _trace(ctx, app, "home_call_refused", why=str(why)[:80])
        return None, (f"error: the network policy refuses the home hub's "
                      f"address ({why}), so nothing was contacted.")
    now = time.monotonic()
    until = _DOWN.get(base, 0.0)
    if until > now:
        _trace(ctx, app, "home_call_skipped_down", target=label,
               wait=round(until - now))
        return None, (f"error: the home hub did not answer a moment ago, so "
                      f"it was not tried again for {label} (next try in about "
                      f"{max(1, round(until - now))}s). Nothing changed. Say "
                      "that to him rather than calling again.")
    env = str(getattr(cfg, "home_token_env", "") or "").strip()
    # a token pasted into an env file usually carries a trailing newline; sent
    # as is, the header is refused and the hub reads as down
    token = os.environ.get(env, "").strip() if env else ""
    if not token:
        return None, (f"error: the home hub's token is not set (the "
                      f"environment variable {env or 'home.token_env'} is "
                      "empty), so nothing was contacted.")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S,
                                     transport=_TRANSPORT) as client:
            r = await client.request(
                method, base + path, json=body,
                headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json"})
    except httpx.HTTPError as e:
        _DOWN[base] = now + COOLDOWN_S
        _trace(ctx, app, "home_call_failed", target=label,
               err=type(e).__name__)
        return None, (f"error: the home hub did not answer for {label} "
                      f"({type(e).__name__}), so nothing changed. It will not "
                      f"be tried again for {int(COOLDOWN_S)}s.")
    except Exception as e:       # noqa: BLE001 - a bad URL or token, not a
        # down hub: no cool-down, and only the type is said, because the
        # message of a header error can carry the token itself
        _trace(ctx, app, "home_call_failed", target=label,
               err=type(e).__name__)
        return None, (f"error: the request to the home hub for {label} could "
                      f"not be made ({type(e).__name__}), so nothing changed. "
                      "home.base_url or the token may be malformed.")
    if r.status_code in (401, 403):
        _trace(ctx, app, "home_call_failed", target=label,
               status=r.status_code)
        return None, ("error: the home hub refused the token, so nothing "
                      "changed. The token needs replacing.")
    if r.status_code == 404:
        _trace(ctx, app, "home_call_failed", target=label, status=404)
        return None, (f"error: the home hub does not know {label}, so "
                      "nothing changed. The id in home.entities may be wrong.")
    if r.status_code >= 400:
        if r.status_code >= 500:
            _DOWN[base] = now + COOLDOWN_S
        _trace(ctx, app, "home_call_failed", target=label,
               status=r.status_code)
        return None, (f"error: the home hub answered {r.status_code} for "
                      f"{label}, so nothing changed.")
    _DOWN.pop(base, None)
    try:
        return r.json(), None
    except ValueError:
        return {}, None


def _label(cfg, eid: str) -> str:
    return f"{entities(cfg).get(eid, eid)} ({eid})"


async def home_devices(args, ctx, app=None) -> str:
    """The configured devices. Reads config only; contacts nothing."""
    cfg = _cfg_of(ctx, app)
    if not configured(cfg):
        return _not_configured()
    lines = [f"- {n} ({e})" for e, n in entities(cfg).items()]
    return ("His configured devices (only these can be reached):\n"
            + "\n".join(lines))


async def home_state(args, ctx, app=None) -> str:
    """Read one configured device's state. A read: no card."""
    cfg = _cfg_of(ctx, app)
    if not configured(cfg):
        return _not_configured()
    raw = (args or {}).get("device")
    eid = resolve(cfg, raw)
    if eid is None:
        return _unknown(cfg, raw)
    label = _label(cfg, eid)
    data, err = await _request(cfg, "GET", f"/api/states/{eid}", ctx, app,
                               label)
    if err:
        return err
    data = data if isinstance(data, dict) else {}
    state = " ".join(str(data.get("state", "unknown")).split())[:40]
    attrs = data.get("attributes") if isinstance(data.get("attributes"),
                                                 dict) else {}
    bits = []
    for key in ("current_temperature", "temperature", "brightness",
                "humidity"):
        v = attrs.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            bits.append(f"{key.replace('_', ' ')} {v}")
    unit = attrs.get("unit_of_measurement")
    if isinstance(unit, str) and unit and len(unit) <= 8:
        state += " " + unit
    return f"{label} is {state}" + (f" ({', '.join(bits)})" if bits else "")


async def _write(name: str, args, ctx, app) -> str:
    cfg = _cfg_of(ctx, app)
    if not configured(cfg):
        return _not_configured()
    raw = (args or {}).get("device")
    eid = resolve(cfg, raw)
    if eid is None:
        return _unknown(cfg, raw)
    domain = eid.split(".", 1)[0]
    label = _label(cfg, eid)
    if name == "home_set_temperature":
        if domain != "climate":
            return (f"refused: {label} is not a thermostat, so its "
                    "temperature cannot be set. Nothing changed.")
        t = (args or {}).get("temperature")
        try:
            t = float(t)
        except (TypeError, ValueError):
            t = float("nan")
        if not math.isfinite(t) or not 0 <= t <= 100:
            return ("error: home_set_temperature needs a temperature as a "
                    "number. Nothing changed.")
        t = int(t) if t == int(t) else round(t, 1)
        service, body = "set_temperature", {"entity_id": eid,
                                            "temperature": t}
        change = f"Set {label} to {t} degrees"
    else:
        if domain not in _SWITCHABLE:
            return (f"refused: {label} cannot be switched on or off. "
                    "Nothing changed.")
        service = "turn_on" if name == "home_turn_on" else "turn_off"
        body = {"entity_id": eid}
        change = ("Turn on " if service == "turn_on" else "Turn off ") + label
    # THE CARD COMES FIRST AND NAMES THE DEVICE AND THE CHANGE. With no way
    # to ask him, nothing is sent: a write that cannot be approved is refused.
    ask = getattr(app, "_ask_approval", None) if app is not None else None
    if ask is None:
        _trace(ctx, app, "home_gate", tool=name, target=eid, granted=False,
               why="no_card")
        return ("refused: there is no way to ask him for this change here, so "
                f"nothing was sent and {label} was not changed.")
    task_id = getattr(ctx, "task_id", None)
    if task_id is None:
        new_id = getattr(app, "_new_request_id", None)
        task_id = new_id() if callable(new_id) else 0
    try:
        granted = bool(await ask(task_id, change, "", label="Home",
                                 kind="command", wants=change + "?",
                                 target=eid, needs=("target",)))
    except Exception as e:        # noqa: BLE001 - no card, no change
        _trace(ctx, app, "home_gate", tool=name, target=eid, granted=False,
               err=type(e).__name__)
        return ("error: the approval card could not be sent, so nothing was "
                f"sent and {label} was not changed.")
    _trace(ctx, app, "home_gate", tool=name, target=eid, granted=granted)
    if not granted:
        return (f"denied: he did not approve this, so nothing was sent and "
                f"{label} was not changed.")
    _, err = await _request(cfg, "POST", f"/api/services/{domain}/{service}",
                            ctx, app, label, body=body)
    if err:
        return err
    return f"done: {change[0].lower() + change[1:]}."


async def home_turn_on(args, ctx, app=None) -> str:
    return await _write("home_turn_on", args, ctx, app)


async def home_turn_off(args, ctx, app=None) -> str:
    return await _write("home_turn_off", args, ctx, app)


async def home_set_temperature(args, ctx, app=None) -> str:
    return await _write("home_set_temperature", args, ctx, app)
