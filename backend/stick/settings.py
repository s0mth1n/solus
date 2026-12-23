"""Settings he changes from chat, written where the setting really lives.

The rule this module exists to keep: a setting changed in chat and the file
disagreeing is impossible. Each key below names its home - config.yaml, the
services file, or the store - and apply() writes THAT, then says what it did
in his words and what it was before. Nothing lives only in the running
process.

Every change is also logged as an owner-visible action, so "undo that"
reverts it through the same path as any other change he made.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import doctor

# key -> what it is, where it lives, how a value is read and checked
#
#   home    "yaml" (config.yaml, section/key), "services" (services.json),
#           or "store" (the sqlite store, which is a file too)
#   restart True when the running process reads it only at boot
#   ask     True when the change is security-relevant and needs a card
#   kind    "limit" (a safety limit: what it may spend, run or let in) or
#           "preference" (how he likes it to behave). VISION rule 49: those
#           are the only two reasons a setting exists; everything else is
#           automatic, so a knob that is neither does not belong here.
SPECS = {
    "quiet_hours": {
        "kind": "preference",
        "home": "yaml", "section": None, "keys": ("quiet_start", "quiet_end"),
        "restart": False, "ask": False,
        "what": "quiet hours",
        "bound": "two whole hours 0-23, like 23-07",
    },
    "voice": {
        "kind": "preference",
        "home": "store", "kv": "voice_out",
        "restart": False, "ask": False,
        "what": "voice replies",
        "bound": "on, off or always",
    },
    # THE DAILY BRIEF IS A SETTING NOW (F of the no-commands plan, 12-21).
    # /brief was the one control with no tool at all: agent._PLAIN_CONTROLS
    # answered two exact phrases by hopping into _command, and chat may not
    # reach the dispatcher any more. Its value is one string so on, off and a
    # time all parse the same way: "off", or the time it comes at ("07:30").
    # "on" keeps whatever time is already set.
    "brief": {
        "kind": "preference",
        "home": "store", "kv": "brief_on",
        "restart": False, "ask": False,
        "what": "the daily brief",
        "bound": "on, off, or a time like 07:30",
    },
    "model": {
        "kind": "preference",
        "home": "store", "chat_setting": "model",
        "restart": False, "ask": False,
        "what": "the chat model",
        "bound": "a provider entry name from config.yaml",
    },
    "cap": {
        "kind": "limit",
        "home": "store", "budget": True,
        "restart": False, "ask": False,
        "what": "the daily spend cap",
        "bound": "a USD amount 0 or more (0 = no cap)",
    },
    "shell": {
        "kind": "limit",
        "home": "services", "service": "shell",
        "restart": False, "ask": True,
        "what": "the shell",
        "bound": "on or off",
    },
    "browser": {
        "kind": "limit",
        "home": "services", "service": "browser",
        "restart": True, "ask": True,
        "what": "the browser",
        "bound": "on or off",
    },
    "allowlist": {
        "kind": "limit",
        "home": "yaml", "section": "telegram", "keys": ("allowed_users",),
        "restart": True, "ask": True,
        "what": "who may talk to it",
        "bound": "numeric Telegram user ids",
    },
}


def _cfg_path(cfg) -> str:
    return getattr(cfg, "_loaded_from", "") or ""


def _on_off(value):
    v = str(value).strip().lower()
    if v in ("on", "true", "yes", "1", "enable", "enabled"):
        return True
    if v in ("off", "false", "no", "0", "disable", "disabled"):
        return False
    return None


#: a time the daily brief can come at: 7:30, 07:30, or a bare hour 7
_BRIEF_TIME = re.compile(r"(\d{1,2})(?::(\d{2}))?")


def _parse_hours(value):
    raw = str(value).replace(" ", "")
    for sep in ("-", "to", ".."):
        if sep in raw:
            a, _, b = raw.partition(sep)
            try:
                lo, hi = int(a), int(b)
            except ValueError:
                return None
            if 0 <= lo <= 23 and 0 <= hi <= 23:
                return lo, hi
            return None
    return None


def _yaml_text(cfg):
    """(path, text, why). why is "" only when the file was really read.

    THE CALLER CANNOT TELL TWO STATES FROM ONE None (main 12-17): a config file
    that is not there and a config file that would not open both came back as
    text None, so the sentence he read named one cause for both. why carries
    which it was, in the error's own words where there are any.
    """
    path = _cfg_path(cfg)
    if not path:
        return path, None, "this instance has no config file path"
    if not os.path.exists(path):
        return path, None, ("there is no config file at " + str(path))
    try:
        with open(path, "r", encoding="utf-8") as f:
            return path, f.read(), ""
    except OSError as e:
        return path, None, ("the config file is there but would not open ("
                            + str(getattr(e, "strerror", "") or e) + ")")


def _write(path: str, text: str) -> None:
    mode = os.stat(path).st_mode & 0o777
    tmp = path + ".setting-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _set_list(text: str, section: str, key: str, values: list):
    """Replace one YAML list on its own line, keeping every other line."""
    import re
    lines = text.splitlines(keepends=True)
    start, end, indent = 0, len(lines), 0
    if section:
        si = None
        for i, ln in enumerate(lines):
            if re.match(rf"^{re.escape(section)}:\s*(#.*)?$", ln):
                si = i
                break
        if si is None:
            return None
        indent = None
        for ln in lines[si + 1:]:
            if not ln.strip() or ln.strip().startswith("#"):
                continue
            indent = len(ln) - len(ln.lstrip())
            break
        if not indent:
            return None
        start = si + 1
        for j in range(start, len(lines)):
            ln = lines[j]
            if ln.strip() and not ln.strip().startswith("#") \
                    and len(ln) - len(ln.lstrip()) == 0:
                end = j
                break
    pat = re.compile(rf"^(\s*){re.escape(key)}:(.*)$")
    body = "[" + ", ".join(str(v) for v in values) + "]"
    for j in range(start, end):
        m = pat.match(lines[j].rstrip("\n"))
        if m and len(m.group(1)) == indent:
            keep = ""
            tail = m.group(2)
            if "#" in tail:
                keep = "  " + tail[tail.index("#"):]
            lines[j] = f"{' ' * indent}{key}: {body}{keep}\n"
            return "".join(lines)
    return None


def _services_path(cfg) -> str:
    return os.path.join(cfg.data_dir, "services.json")


def _services(cfg) -> dict:
    try:
        with open(_services_path(cfg)) as f:
            cur = json.load(f)
        return cur if isinstance(cur, dict) else {}
    except (OSError, ValueError):
        return {}


def current(cfg, store, key: str):
    """The value in force right now, read from its real home."""
    spec = SPECS[key]
    if key == "quiet_hours":
        return [cfg.quiet_start, cfg.quiet_end]
    if key == "voice":
        return store.kv_get("voice_out") or "on"
    if key == "brief":
        if str(store.kv_get("brief_on", "1")) == "0":
            return "off"
        return str(store.kv_get("brief_at")
                   or f"{int(cfg.brief_hour):02d}:{int(cfg.brief_minute):02d}")
    if key == "model":
        from . import usage  # noqa: F401  (kept for symmetry of imports)
        st = store.kv_get("chat_settings", "{}")
        try:
            return json.loads(st).get("model") or "auto"
        except ValueError:
            return "auto"
    if key == "cap":
        try:
            return float(store.kv_get("budget_usd", 0) or 0)
        except (TypeError, ValueError):
            return 0.0
    if spec["home"] == "services":
        return bool(_services(cfg).get(spec["service"],
                                       getattr(cfg, f"{spec['service']}_enabled",
                                               False)))
    if key == "allowlist":
        return list(cfg.allowed_users)
    return None


def listing(cfg, store) -> list:
    """Every setting he can change, read from its real home, for a settings
    screen: its name in his words, whether it is a limit or a preference
    (VISION rule 49), the value in force and what values it takes. A value
    that cannot be read says so rather than inventing one."""
    out = []
    for key, spec in SPECS.items():
        try:
            shown = _show(key, current(cfg, store, key))
        except Exception:       # noqa: BLE001 - one unreadable row, not the list
            shown = "could not be read"
        out.append({"key": key, "what": spec.get("what") or key,
                    "kind": spec.get("kind"), "value": shown,
                    "takes": spec.get("bound") or ""})
    return out


def _show(key, value) -> str:
    if key == "quiet_hours" and isinstance(value, (list, tuple)):
        return f"{int(value[0]):02d}:00 to {int(value[1]):02d}:00"
    if key in ("voice", "brief"):
        return str(value)
    if key == "model":
        return str(value)
    if key == "cap":
        return f"${float(value):.2f} a day" if float(value) else "no cap"
    if key == "allowlist":
        return ", ".join(str(v) for v in value) or "nobody"
    return "on" if value else "off"


def parse(cfg, key: str, value):
    """(ok, new_value, error). Range-checks against the real bound."""
    spec = SPECS[key]
    if key == "quiet_hours":
        parsed = _parse_hours(value)
        if parsed is None:
            return False, None, f"quiet hours take {spec['bound']}"
        return True, list(parsed), ""
    if key == "voice":
        v = str(value).strip().lower()
        if v not in ("on", "off", "always"):
            return False, None, f"voice takes {spec['bound']}"
        return True, v, ""
    if key == "brief":
        v = str(value).strip().lower()
        if v in ("on", "off"):
            return True, v, ""
        m = _BRIEF_TIME.fullmatch(v)
        if not m:
            return False, None, f"the daily brief takes {spec['bound']}"
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return False, None, f"the daily brief takes {spec['bound']}"
        return True, f"{hour:02d}:{minute:02d}", ""
    if key in ("shell", "browser"):
        v = _on_off(value)
        if v is None:
            return False, None, f"{key} takes {spec['bound']}"
        return True, v, ""
    if key == "model":
        names = {p.name for p in cfg.providers}
        v = str(value).strip()
        if v not in names:
            return False, None, (f"{v!r} is not a provider entry; I have: "
                                 + ", ".join(sorted(names)))
        return True, v, ""
    if key == "cap":
        try:
            v = float(str(value).replace("$", "").strip())
        except ValueError:
            return False, None, f"the cap takes {spec['bound']}"
        if v < 0 or v != v:
            return False, None, f"the cap takes {spec['bound']}"
        return True, v, ""
    ids = []
    for part in str(value).replace("+", "").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            return False, None, (f"{part!r} is not a Telegram user id; the "
                                 f"allowlist takes {spec['bound']}")
        ids.append(int(part))
    if not ids:
        return False, None, "the allowlist takes at least one id"
    return True, sorted(ids), ""


def card_for(key: str, before, new):
    """The card a change needs, or None. Only what widens what the agent
    may do asks: turning the shell or browser on, and adding someone to
    the allowlist."""
    spec = SPECS[key]
    if not spec["ask"]:
        return None
    if key in ("shell", "browser"):
        return (f"turn {spec['what']} on (it was off)" if new is True
                else None)
    added = sorted(set(new) - set(before or []))
    if added:
        return (f"allow {', '.join(str(i) for i in added)} to talk to me "
                f"(the allowlist was {_show(key, before)})")
    return None


def apply(cfg, store, key: str, value) -> dict:
    """Change one setting and write its real home. Returns
    {ok, line, old, new, restart} or {ok: False, error}."""
    if key not in SPECS:
        return {"ok": False,
                "error": f"unknown setting {key!r}; I can change: "
                         + ", ".join(sorted(SPECS))}
    spec = SPECS[key]
    before = current(cfg, store, key)
    ok, new, err = parse(cfg, key, value)
    if not ok:
        return {"ok": False, "error": err}
    if new == before:
        return {"ok": True, "old": before, "new": new, "restart": False,
                "line": f"{spec['what']} is already {_show(key, new)}."}
    if spec["home"] == "yaml":
        path, text, why = _yaml_text(cfg)
        if text is None:
            # what the read established, not the commonest cause
            return {"ok": False,
                    "error": (why or "I could not read the config file")
                             + ", so I did not change anything"}
        if key == "quiet_hours":
            text = doctor._set_scalar(text, None, "quiet_start", new[0])
            text = (doctor._set_scalar(text, None, "quiet_end", new[1])
                    if text is not None else None)
        else:
            text = _set_list(text, "telegram", "allowed_users", new)
        if text is None:
            return {"ok": False,
                    "error": "I read the config file and could not find the "
                             "line for that setting in it, so I did not change "
                             "anything"}
        _write(path, text)
    elif spec["home"] == "services":
        path = _services_path(cfg)
        cur = _services(cfg)
        cur[spec["service"]] = new
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cur, f)
        os.replace(tmp, path)
        setattr(cfg, f"{spec['service']}_enabled", new)
    else:
        if key == "voice":
            store.kv_set("voice_out", new)
        elif key == "brief":
            # the same two keys /brief wrote, and the same reason it cleared
            # brief_last: the next fire builds the brief again instead of
            # serving the one rendered under the old settings
            store.kv_set("brief_on", "0" if new == "off" else "1")
            if new not in ("on", "off"):
                hour, _sep, minute = new.partition(":")
                cfg.brief_hour, cfg.brief_minute = int(hour), int(minute)
                store.kv_set("brief_at", new)
            store.kv_set("brief_last", "")
        elif key == "model":
            try:
                st = json.loads(store.kv_get("chat_settings", "{}"))
            except ValueError:
                st = {}
            st["model"] = new
            store.kv_set("chat_settings", json.dumps(st))
        elif key == "cap":
            store.kv_set("budget_usd", str(new))
    # the live config follows the file, so this turn already behaves
    if key == "quiet_hours":
        cfg.quiet_start, cfg.quiet_end = new
        store.kv_set("quiet_hours", json.dumps(new))
    if key == "allowlist":
        cfg.allowed_users = list(new)
    line = (f"{spec['what'].capitalize()} is now {_show(key, new)} "
            f"(it was {_show(key, before)}).")
    if spec["restart"]:
        line += " It takes effect after a restart."
    store.action_log("setting", 0, json.dumps(
        {"key": key, "old": before, "new": new}))
    return {"ok": True, "line": line, "old": before, "new": new,
            "restart": spec["restart"]}


def describe(cfg, store) -> str:
    """Every setting he can change, with the value in force."""
    out = []
    for key in sorted(SPECS):
        out.append(f"{key}: {_show(key, current(cfg, store, key))} "
                   f"({SPECS[key]['what']})")
    return "\n".join(out)


def undo(cfg, store) -> dict:
    """Revert the newest setting change. Reads the same log 'undo that'
    reads, so the two paths cannot disagree."""
    act = store.action_last()
    if not act or (act.get("kind") or "") != "setting":
        return {"ok": False, "error": "nothing to undo"}
    return undo_action(cfg, store, act)


def undo_action(cfg, store, act: dict) -> dict:
    try:
        payload = json.loads(act.get("note") or "{}")
    except ValueError:
        return {"ok": False, "error": "that change is not readable"}
    key, old = payload.get("key"), payload.get("old")
    if key not in SPECS:
        return {"ok": False, "error": "that change is not a setting I know"}
    if key == "quiet_hours":
        res = apply(cfg, store, key, f"{int(old[0])}-{int(old[1])}")
    elif key == "allowlist":
        res = apply(cfg, store, key, ",".join(str(i) for i in old))
    elif key == "cap":
        res = apply(cfg, store, key, str(old))
    else:
        res = apply(cfg, store, key, "on" if old is True else
                    "off" if old is False else str(old))
    store.action_done(int(act["id"]))
    if res.get("ok"):
        return {"ok": True,
                "line": f"Undone - {SPECS[key]['what']} is back to "
                        f"{_show(key, old)}."}
    return res
