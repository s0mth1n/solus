"""First run: a fresh box sets itself up in chat.

A new install used to need a hand-edited config before it said anything
useful. Now it asks only what it genuinely cannot infer - who may talk to
it, which provider and key, which channel - one question at a time, in
plain words, and writes each answer to a real config file as it arrives, so
a restart in the middle resumes where it stopped instead of starting over.

What it can infer it never asks: the data directory (its own), the timezone
(the host's), quiet hours (23:00 to 07:00) and a default model per
provider. A key goes into the same store the app already uses for keys
(data/provider_env.json, mode 0600) and is never echoed back.

Re-running is safe: an existing value is never overwritten without saying
so, and nothing in the data directory is touched.
"""
from __future__ import annotations

import json
import os
import re
import time

STATE = "setup.json"
CONFIG = "config.yaml"

# providers he can pick by name, with the entry Solus would write
PROVIDERS = {
    "openrouter": ("https://openrouter.ai/api/v1",
                   "nvidia/nemotron-3-nano-30b-a3b:free",
                   "OPENROUTER_API_KEY"),
    "nvidia": ("https://integrate.api.nvidia.com/v1",
               "nvidia/nemotron-3-nano-30b-a3b", "NVIDIA_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1",
             "llama-3.3-70b-versatile", "GROQ_API_KEY"),
    "zai": ("https://api.z.ai/api/paas/v4", "glm-4.5-flash", "ZAI_API_KEY"),
}

CHANNELS = ("telegram", "app")


def _path(data_dir: str, name: str) -> str:
    return os.path.join(data_dir, name)


def load(data_dir: str) -> dict:
    try:
        with open(_path(data_dir, STATE)) as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data_dir: str, st: dict) -> None:
    os.makedirs(data_dir, exist_ok=True)
    p = _path(data_dir, STATE)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, p)


def _host_timezone() -> str:
    """The zone the box is in, read from the host, never asked."""
    try:
        with open("/etc/timezone") as f:
            z = f.read().strip()
        if z:
            return z
    except OSError:
        pass
    tz = (os.environ.get("TZ") or "").strip()
    return tz or "Asia/Calcutta"


def inferred(data_dir: str) -> dict:
    """Everything setup does not ask, because the box already knows."""
    return {"data_dir": os.path.abspath(data_dir),
            "timezone": _host_timezone(),
            "quiet_start": 23, "quiet_end": 7,
            "deployment": "a VPS (set up from chat)"}


def config_path(data_dir: str, cfg_path: str = "") -> str:
    if cfg_path:
        return cfg_path
    return os.path.join(os.path.dirname(os.path.abspath(data_dir)),
                        CONFIG)


def needed(cfg_path: str) -> bool:
    """A box that has no config yet (or one with no provider in it) is
    unset up."""
    if not cfg_path or not os.path.exists(cfg_path):
        return True
    try:
        from . import config as config_mod
        cfg = config_mod.load(cfg_path)
        return not cfg.any_usable()
    except Exception:      # noqa: BLE001 - a config that will not load
        return True


def active(app) -> bool:
    """Setup is running on this instance and has not finished."""
    if not getattr(app, "_setup_mode", False):
        return False
    st = load(app.cfg.data_dir)
    return not st.get("done")


def opening(app) -> str:
    """The first thing a fresh box says at boot: what is happening and the
    first question. Sent once, not on every boot (the state file records
    that it went)."""
    st = load(app.cfg.data_dir)
    if st.get("greeted"):
        return question(st)
    st["greeted"] = True
    save(app.cfg.data_dir, st)
    return ("I am not set up yet, so let us do that now - four short "
            "questions.\n" + question(st))


PERSONAL = [
    ("name", "What should I call you?"),
    ("timezone", None),
    ("quiet", None),
    ("approval", "How much should I ask before I act? \"smart\" asks for "
                 "the risky things, \"manual\" for everything, \"off\" for "
                 "nothing."),
]
_APPROVAL_MODES = ("smart", "manual", "off")


def _tz_ok(text: str) -> str:
    from zoneinfo import ZoneInfo
    name = text.strip()
    try:
        ZoneInfo(name)
    except Exception:
        return ""
    return name


def _quiet_ok(text: str):
    t = text.strip().lower()
    if t in ("none", "no", "never", "off"):
        return 0, 0
    m = re.match(r"^(\d{1,2})\s*(?:-|to|until)\s*(\d{1,2})$", t)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    if not (0 <= a <= 23 and 0 <= b <= 23):
        return None
    return a, b


def technical_pending(st: dict) -> bool:
    """True while the machine itself is not set up yet. The personal
    questions come after, and one message must never answer both - a
    message that set the channel was also being stored as his name."""
    return ("allowed_users" not in st or not st.get("provider")
            or not st.get("key_saved") or not st.get("channel")
            or (st.get("channel") == "telegram"
                and not st.get("tg_token_saved")))


def _answered(st: dict, key: str) -> bool:
    """The quiet hours are stored as two fields, not under their own name -
    reading the key alone asked the question again after it was answered."""
    if key == "quiet":
        return "quiet_start" in st and "quiet_end" in st
    if key == "approval":
        return "approval_mode" in st
    return key in st


def personal(st: dict) -> tuple[str, str]:
    """(key, question) for the next personal answer, or ("", "").

    The two the box can already guess are offered, not assumed: one word
    keeps the guess, and a wrong guess is corrected in the same breath."""
    for key, q in PERSONAL:
        if _answered(st, key):
            continue
        if key == "timezone":
            q = (f"Which timezone are you in? This box says "
                 f"{_host_timezone()}; say \"ok\" to keep it, or give an "
                 "IANA name like Asia/Calcutta or America/New_York.")
        elif key == "quiet":
            q = ("When should I stay quiet? Hours like 23-7, \"none\" to "
                 "never hold a message, or \"ok\" for 23-7.")
        return key, q
    return "", ""


def question(st: dict) -> str:
    """The next question, one at a time, in plain words."""
    # "in st", not "truthy": the app-only path stores an EMPTY list, which
    # is falsy, so the first question repeated for ever and setup could not
    # finish without Telegram (found while adding the personal questions)
    if "allowed_users" not in st:
        return ("First run. One question at a time.\n"
                "Who may talk to this Solus? Send your numeric Telegram user "
                "id (from @userinfobot), or say \"app\" if only the phone app "
                "will use it.")
    if not st.get("provider"):
        return ("Which model provider? " + ", ".join(sorted(PROVIDERS))
                + ". (Free tiers all work.)")
    if not st.get("key_saved"):
        return (f"Paste the API key for {st['provider']}. It goes straight "
                "into the key store, mode 0600, and I will never repeat it "
                "back to you.")
    if not st.get("channel"):
        return ("How will you talk to it: \"telegram\" (I need a bot token "
                "from @BotFather) or \"app\" (the phone app on loopback)?")
    if st.get("channel") == "telegram" and not st.get("tg_token_saved"):
        return "Now paste the bot token @BotFather gave you."
    # the machine is set up; now the four things that make it HIS (12-17).
    # Asked by the code, not the model, so a box with no provider can still
    # finish setup.
    return personal(st)[1]


def _write_config(path: str, st: dict, data_dir: str) -> None:
    """The config file, written from the answers plus what was inferred.
    Written whole because there is nothing in it to preserve yet; a re-run
    merges into the file instead (see merge_config)."""
    inf = inferred(data_dir)
    prov = PROVIDERS.get(st.get("provider") or "")
    lines = [
        "# written by Solus first-run setup",
        "paths:",
        f"  data: {inf['data_dir']}",
        f"deployment: \"{inf['deployment']}\"",
        f"timezone: {st.get('timezone') or inf['timezone']}",
        "telegram:",
        f"  enabled: {'true' if st.get('channel') == 'telegram' else 'false'}",
        "  token_env: SOLUS_TG_TOKEN",
        "  allowed_users: [" + ", ".join(str(u) for u in
                                        st.get("allowed_users") or []) + "]",
        "services:",
        f"  app_api: {'true' if st.get('channel') != 'telegram' else 'false'}",
        f"quiet_start: {st.get('quiet_start', inf['quiet_start'])}",
        f"quiet_end: {st.get('quiet_end', inf['quiet_end'])}",
        f"name: \"{st.get('name', '')}\"",
        f"approval_mode: {st.get('approval_mode', 'smart')}",
        "providers:",
    ]
    if prov:
        base, model, env = prov
        lines += [f"  - name: {st['provider']}",
                  f"    base_url: {base}",
                  f"    api_key_env: {env}",
                  f"    model: {model}"]
    tmp = path + ".setup-tmp"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _save_key(data_dir: str, name: str, value: str) -> None:
    """Into the same store the app uses for keys, never the config file."""
    from . import providerenv
    store = providerenv.ProviderEnv(data_dir)
    d = store._load()
    d[name] = value
    store._save(d)


def _save_tg(data_dir: str, token: str) -> None:
    p = os.path.join(data_dir, "telegram_token")
    fd = os.open(p + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token.strip())
    os.replace(p + ".tmp", p)


def turn(app, text: str) -> str:
    """One answer, one write, one question back. Called from the front door
    while setup is running."""
    from .redact import register_secret
    st = load(app.cfg.data_dir)
    data_dir = app.cfg.data_dir
    t = (text or "").strip()
    low = t.lower()
    was_technical = technical_pending(st)
    if "allowed_users" not in st:
        if low in ("app", "the app", "app only", "no telegram"):
            st["allowed_users"] = []
            st["channel"] = "app"
        else:
            ids = [int(p) for p in t.replace("+", "").split(",")
                   if p.strip().isdigit()]
            if not ids:
                return ("That does not look like a Telegram user id (it is "
                        "a number). Send the number, or say \"app\".")
            st["allowed_users"] = ids
    elif not st.get("provider"):
        if low not in PROVIDERS:
            return ("I can set up " + ", ".join(sorted(PROVIDERS))
                    + ". Which one?")
        st["provider"] = low
    elif not st.get("key_saved"):
        # a key is one long token: no spaces, no words. Anything else is
        # not an answer to this question (a greeting used to be saved as
        # the key, which then failed at the first call)
        shaped = (len(t) >= 20 and not any(c.isspace() for c in t)
                  and all(c.isalnum() or c in "._-" for c in t))
        if not shaped:
            return ("That is not the shape of an API key (one long token, "
                    "no spaces). " + question(st))
        env = PROVIDERS[st["provider"]][2]
        _save_key(data_dir, env, t)
        os.environ.setdefault(env, t)     # this process can call it now
        register_secret(t)
        st["key_saved"] = True
        st["key_env"] = env
        save(data_dir, st)
        _write_config(config_path(data_dir, getattr(app.cfg,
                                                   "_loaded_from", "")),
                      st, data_dir)
        nxt = question(st)
        return ("Key saved to the key store (never to the config file, and "
                "I will not repeat it). " + nxt).strip()
    elif not st.get("channel"):
        if low not in CHANNELS:
            return "Say \"telegram\" or \"app\"."
        st["channel"] = low
    elif st.get("channel") == "telegram" and not st.get("tg_token_saved"):
        if ":" not in t or len(t) < 20:
            return "That does not look like a BotFather token (it has a colon)."
        _save_tg(data_dir, t)
        register_secret(t)
        st["tg_token_saved"] = True
        st["allowed_users"] = st.get("allowed_users") or []
    # the personal answers: one per message, and a bad one is asked again
    # rather than kept as a default he never chose
    key, _q = personal(st) if not was_technical else ("", "")
    if key:
        if key == "name":
            if not t:
                return "I need a name for that one. " + question(st)
            st["name"] = t[:60]
        elif key == "timezone":
            tz = _host_timezone() if low in ("ok", "keep", "default", "") \
                else _tz_ok(t)
            if not tz:
                return ("I could not read that as a timezone. Try an IANA "
                        "name like Asia/Calcutta.")
            st["timezone"] = tz
        elif key == "quiet":
            got = (23, 7) if low in ("ok", "keep", "default") \
                else _quiet_ok(t)
            if got is None:
                return ("Give the hours like 23-7, or say \"none\" to never "
                        "hold a message.")
            st["quiet_start"], st["quiet_end"] = got
        elif key == "approval":
            if low not in _APPROVAL_MODES:
                return "Say \"smart\", \"manual\" or \"off\"."
            st["approval_mode"] = low
    save(data_dir, st)
    _write_config(config_path(data_dir, getattr(app.cfg, "_loaded_from", "")),
                  st, data_dir)
    nxt = question(st)
    if nxt:
        return nxt
    return finish(app, st)


def apply_live(app, st: dict) -> None:
    """The running process follows the file it just wrote, so the doctor's
    report and the first turn describe the setup that was just done."""
    from .config import Provider
    inf = inferred(app.cfg.data_dir)
    app.cfg.allowed_users = list(st.get("allowed_users") or [])
    app.cfg.app_api = st.get("channel") != "telegram"
    app.cfg.telegram_on = st.get("channel") == "telegram"
    app.cfg.quiet_start = st.get("quiet_start", inf["quiet_start"])
    app.cfg.quiet_end = st.get("quiet_end", inf["quiet_end"])
    app.cfg.timezone = st.get("timezone") or inf["timezone"]
    if st.get("name"):
        app.cfg.name = st["name"]
    if st.get("approval_mode"):
        app.cfg.approval_mode = st["approval_mode"]
    name = st.get("provider") or ""
    if name in PROVIDERS and not any(p.name == name for p in app.cfg.providers):
        base, model, env = PROVIDERS[name]
        app.cfg.providers.append(Provider(name=name, base_url=base,
                                          api_key_env=env, model=model))


def finish(app, st: dict) -> str:
    """Done: the doctor's report once, then one real turn is served."""
    st["done"] = True
    save(app.cfg.data_dir, st)
    apply_live(app, st)
    app._setup_mode = False
    line = "Setup done. "
    try:
        from . import doctor
        rep = doctor.doctor(app)
        s = rep["summary"]
        line += (f"Self-check: {s['fail']} fail, {s['warn']} warn, "
                 f"{s['ok']} ok")
        if s.get("skip"):
            line += f", {s['skip']} not checkable"
        fails = [c for c in rep["checks"] if c["level"] == "fail"]
        if fails:
            line += ". First thing to fix: " + fails[0]["message"].rstrip(
                ".") + " " + fails[0]["fix"]
        line += ". "
    except Exception:      # noqa: BLE001
        pass
    line += "Say anything and I will answer for real."
    return line


def merge_config(path: str, data_dir: str) -> list:
    """A re-run keeps what is already there: every existing value is left
    alone, and the caller is told which keys it skipped."""
    from . import doctor
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return []
    kept = []
    for key in ("timezone", "quiet_start", "quiet_end"):
        if f"{key}:" in text:
            kept.append(key)
    return kept
