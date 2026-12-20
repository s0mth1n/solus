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

CHANNELS = ("telegram", "app", "whatsapp")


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


_ZONE_FILE = "/etc/timezone"


def _box_timezone() -> str:
    """The zone this box states, or "" when it does not state one.

    THE READING, WITH NO GUESS IN IT (main 12-20). The fallback below is the
    owner's zone, and it used to be returned from the one function callers
    read as the box's own answer. A box with no /etc/timezone (the CI
    runner) then looked like a box in India, so Agent._zone_for_prompt saw a
    configured Asia/Calcutta equal to "the box's zone" and told the model to
    ask him which zone he is in about the zone he had set.
    """
    try:
        with open(_ZONE_FILE) as f:
            z = f.read().strip()
        if z:
            return z
    except OSError:
        pass
    return (os.environ.get("TZ") or "").strip()


def _host_timezone() -> str:
    """The zone first-run offers him: the box's if it states one, else his.

    A box that cannot say its zone is not India, so this value is a guess
    and the question that shows it says so (see personal()); anything that
    needs to know whether the box actually said something reads
    _box_timezone instead.
    """
    return _box_timezone() or "Asia/Calcutta"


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
    # A REPAIR IS A SETUP THAT IS RUNNING AGAIN (row 105): the first run has
    # already set done, and without this the reopened questions would be
    # treated as ordinary messages and answered by the model.
    return bool(st.get("repair")) or not st.get("done")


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


_ZONE_SHAPE = re.compile(
    r"^(?:UTC|GMT|Etc/[A-Za-z0-9_+\-]+"
    r"|[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)+)$")


def _well_formed_zone(name: str) -> bool:
    """Does this look like an IANA name at all (Area/Location, UTC, ...)?

    Shape only. It is what lets a box with no database say "I cannot check
    that" instead of "that is not a timezone" (main 12-20, #293)."""
    return bool(_ZONE_SHAPE.match((name or "").strip()))


def _tz_refusal(name: str) -> str:
    """Why a zone answer cannot be kept, in his words; "" when it can.

    A BOX WITH NO ZONE DATABASE CANNOT JUDGE A NAME, SO IT DOES NOT (main
    12-20, #293). It used to answer "I could not read that as a timezone" to
    every IANA name, which is a false statement about his answer and leaves
    setup with one way through: "ok", which stored the guess unchecked. Now
    the missing database is what is said, with the fix, and nothing is
    stored until the name can actually be read."""
    from . import dates as _dates
    key = (name or "").strip()
    try:
        _dates.load(key)
        return ""
    except _dates.ZoneUnavailable as e:
        if not _dates.database_present() and _well_formed_zone(key):
            return e.sentence()
        return ("I could not read that as a timezone. Try an IANA name "
                "like Asia/Calcutta.")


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
            # THE GUESS IS STILL OFFERED WHEN THE BOX CANNOT SAY ONE (main
            # 12-20). Row 105 says ask, and asking is not the same as
            # ignoring the box: one word keeps the guess. Dropping it on a
            # box with no /etc/timezone made him type an IANA name where
            # every other box takes "ok", so the guess stays and only its
            # provenance changes - the box said it, or I am assuming it.
            box = _box_timezone()
            guess = _host_timezone()
            q = ((f"Which timezone are you in? This box says {box}; say "
                  "\"ok\" to keep it, or give an IANA name like "
                  "Asia/Calcutta or America/New_York.") if box else
                 ("Which timezone are you in? I could not read one from "
                  f"this box; I would assume {guess} - say \"ok\" to keep "
                  "that, or give an IANA name like Asia/Calcutta or "
                  "America/New_York."))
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
                "from @BotFather), \"whatsapp\" (Meta's Cloud API: three "
                "values from the app dashboard) or \"app\" (the phone app "
                "on loopback)?")
    if st.get("channel") == "telegram" and not st.get("tg_token_saved"):
        return "Now paste the bot token @BotFather gave you."
    if st.get("channel") == "whatsapp" and not st.get("wa_done"):
        from .waonboard import question as wa_question
        q = wa_question(st)
        if q:
            return q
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
        "whatsapp:",
        f"  enabled: {'true' if st.get('channel') == 'whatsapp' else 'false'}",
        "  allowed_numbers: [" + ", ".join(
            n for n in (st.get("wa_numbers") or "").split(",") if n) + "]",
        "services:",
        f"  app_api: {'true' if st.get('channel') == 'app' else 'false'}",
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


def _save_wa(app, st: dict) -> None:
    """The Meta fields into the write-only store the Messaging page uses.
    Never config.yaml and never the repo: whatsapp.load_credentials reads
    them from here (or from the environment file)."""
    from .messaging import Messaging
    from .redact import register_secret
    from .waonboard import fields
    for key in ("wa_access_token", "wa_app_secret"):
        if st.get(key):
            register_secret(st[key])
    Messaging(app.cfg.data_dir).update("whatsapp", True, fields(st), [])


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
    if st.get("repair"):
        return _repair_turn(app, st, t)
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
            return "Say \"telegram\", \"whatsapp\" or \"app\"."
        st["channel"] = low
    elif st.get("channel") == "telegram" and not st.get("tg_token_saved"):
        if ":" not in t or len(t) < 20:
            return "That does not look like a BotFather token (it has a colon)."
        _save_tg(data_dir, t)
        register_secret(t)
        st["tg_token_saved"] = True
        st["allowed_users"] = st.get("allowed_users") or []
    elif st.get("channel") == "whatsapp" and not st.get("wa_done"):
        # the Meta fields, one per message, checked before they are kept
        # (ported from Hermes' whatsapp setup wizard; see waonboard)
        from .waonboard import take as wa_take
        reply, done = wa_take(st, t)
        if done:
            _save_wa(app, st)
            st["wa_done"] = True
        save(data_dir, st)
        _write_config(config_path(data_dir, getattr(app.cfg,
                                                   "_loaded_from", "")),
                      st, data_dir)
        return reply
    # the personal answers: one per message, and a bad one is asked again
    # rather than kept as a default he never chose
    key, _q = personal(st) if not was_technical else ("", "")
    if key:
        if key == "name":
            if not t:
                return "I need a name for that one. " + question(st)
            st["name"] = t[:60]
        elif key == "timezone":
            # the guess "ok" keeps is validated too: a zone nothing could
            # read is not stored just because he did not type it
            tz = _host_timezone() if low in ("ok", "keep", "default", "") \
                else t.strip()
            why = _tz_refusal(tz)
            if why:
                return why + " " + question(st)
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
    app.cfg.app_api = st.get("channel") == "app"
    app.cfg.telegram_on = st.get("channel") == "telegram"
    app.cfg.whatsapp_on = st.get("channel") == "whatsapp"
    app.cfg.whatsapp_allowed = [n for n in (st.get("wa_numbers") or "")
                               .split(",") if n]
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


REPAIR = ("name", "timezone", "quiet", "approval", "provider")


def repair_status(app) -> str:
    """What is set and what is missing, in one line - and never a secret.

    THE STATUS IS THE FIRST THING A REPAIR SHOWS (main 12-17). Hermes' wizard
    lists each platform as configured or not before it asks anything, so a
    person re-running it knows what state they are in. Solus had no such line:
    the setup state was a file and the doctor spoke in fail/warn counts.
    """
    st = load(app.cfg.data_dir)
    bits = [f"name {st.get('name') or 'not set'}",
            f"timezone {st.get('timezone') or 'not set'}"]
    qs, qe = st.get("quiet_start"), st.get("quiet_end")
    if qs is None or qe is None:
        bits.append("quiet not set")
    else:
        bits.append("quiet none" if qs == qe else f"quiet {qs}-{qe}")
    bits += [f"approval {st.get('approval_mode') or 'not set'}",
             f"provider {st.get('provider') or 'not set'}",
             # NEVER THE VALUE: the key lives in the 0600 key store and is
             # not repeated back, which is what the setup step already
             # promises. "set" is the fact he needs.
             "key " + ("set" if st.get("key_saved") else "not set"),
             f"channel {st.get('channel') or 'not set'}"]
    return "Setup: " + ", ".join(bits) + "."


def _repair_label(st: dict, key: str) -> str:
    if key == "name":
        return "The name I call you"
    if key == "timezone":
        return "Your timezone"
    if key == "quiet":
        return "Quiet hours"
    if key == "approval":
        return "How much I ask before I act (smart, manual, off)"
    if key == "provider":
        return "The model provider (" + ", ".join(sorted(PROVIDERS)) + ")"
    if key == "key":
        return "The API key for " + (st.get("provider") or "the provider")
    return key


def repair_question(st: dict) -> str:
    """The next repair question, with the current answer shown so it can be
    kept with one word. Empty when there is nothing left to ask."""
    done = st.get("repair_done") or []
    left = [k for k in (st.get("repair_ask") or REPAIR) if k not in done]
    if not left:
        return ""
    key = left[0]
    if key == "name":
        cur = st.get("name") or "not set"
    elif key == "timezone":
        cur = st.get("timezone") or "not set"
    elif key == "quiet":
        qs, qe = st.get("quiet_start"), st.get("quiet_end")
        cur = "not set" if qs is None else (
            "none" if qs == qe else f"{qs}-{qe}")
    elif key == "approval":
        cur = st.get("approval_mode") or "not set"
    elif key == "key":
        cur = "set" if st.get("key_saved") else "not set"
    else:
        cur = st.get("provider") or "not set"
    return (f"{_repair_label(st, key)}: currently {cur}. "
            "Say a new answer, or \"ok\" to keep it.")


def repair(app) -> str:
    """Reopen the setup questions WITHOUT losing anything he does not change.

    merge_config promised this in its docstring and had no caller (main
    12-17): the code read as if repair were wired, so the gap was invisible -
    a person who wanted to change provider, key, timezone or channel had to
    edit the config by hand. This is that caller. The caller is responsible
    for the owner gate: this reopens questions that can change the provider,
    the key and the channel.
    """
    st = load(app.cfg.data_dir)
    st["repair"] = True
    st["repair_ask"] = list(REPAIR)
    st["repair_done"] = []
    st["repair_changed"] = []
    save(app.cfg.data_dir, st)
    app._setup_mode = True
    return repair_status(app) + "\n" + repair_question(st)


def _patch_config(path: str, st: dict, changed) -> None:
    """Only the keys he changed, written into the file as it stands.

    A whole rewrite would drop anything edited outside setup; the promise is
    that a re-run keeps what is already there, so the untouched lines are left
    byte-identical.
    """
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return
    import re as _re
    vals = {"name": st.get("name", ""),
            "timezone": st.get("timezone", ""),
            "quiet_start": st.get("quiet_start", 23),
            "quiet_end": st.get("quiet_end", 7),
            "approval_mode": st.get("approval_mode", "smart")}
    for key in changed:
        if key == "quiet":
            for k in ("quiet_start", "quiet_end"):
                text = _re.sub(rf"(?m)^{k}:.*$", f"{k}: {vals[k]}", text)
            continue
        if key == "provider":
            prov = PROVIDERS.get(st.get("provider") or "")
            if not prov:
                continue
            base, model, env = prov
            block = ("providers:\n"
                     f"  - name: {st['provider']}\n"
                     f"    base_url: {base}\n"
                     f"    api_key_env: {env}\n"
                     f"    model: {model}")
            if _re.search(r"(?m)^providers:", text):
                text = _re.sub(r"(?ms)^providers:.*\Z", block, text)
            else:
                text = text.rstrip("\n") + "\n" + block + "\n"
            continue
        if key in vals:
            text = _re.sub(rf"(?m)^{key}:.*$", f"{key}: {vals[key]}", text)
    with open(path, "w") as f:
        f.write(text)


def _repair_turn(app, st: dict, text: str) -> str:
    """One repair answer. "ok" keeps the current value; anything else is
    validated exactly as the first-run question validates it."""
    t = (text or "").strip()
    low = t.lower()
    done = st.setdefault("repair_done", [])
    changed = st.setdefault("repair_changed", [])
    left = [k for k in (st.get("repair_ask") or REPAIR) if k not in done]
    if not left:
        return _finish_repair(app, st)
    key = left[0]
    keep = low in ("ok", "keep", "same", "")
    if key == "key":
        if not keep:
            shaped = (len(t) >= 20 and not any(c.isspace() for c in t)
                      and all(c.isalnum() or c in "._-" for c in t))
            if not shaped:
                return ("That is not the shape of an API key (one long "
                        "token, no spaces). " + repair_question(st))
            env = PROVIDERS.get(st.get("provider") or "", ("", "", ""))[2]
            if not env:
                return "Set the provider first. " + repair_question(st)
            _save_key(app.cfg.data_dir, env, t)
            os.environ.setdefault(env, t)
            from .redact import register_secret
            register_secret(t)
            st["key_saved"] = True
            st["key_env"] = env
    elif key == "name":
        if not keep:
            if not t:
                return "I need a name for that one. " + repair_question(st)
            st["name"] = t[:60]
    elif key == "timezone":
        if not keep:
            why = _tz_refusal(t)
            if why:
                return why + " " + repair_question(st)
            st["timezone"] = t.strip()
    elif key == "quiet":
        if not keep:
            got = _quiet_ok(t)
            if got is None:
                return ("Give the hours like 23-7, or say \"none\" to never "
                        "hold a message.")
            st["quiet_start"], st["quiet_end"] = got
    elif key == "approval":
        if not keep:
            if low not in _APPROVAL_MODES:
                return "Say \"smart\", \"manual\" or \"off\"."
            st["approval_mode"] = low
    elif key == "provider":
        if not keep:
            if low not in PROVIDERS:
                return ("I can set up " + ", ".join(sorted(PROVIDERS))
                        + ". Which one?")
            st["provider"] = low
            # a provider without its key is a broken setup, so the key is
            # asked again as part of the change
            st["key_saved"] = False
            st["repair_ask"] = list(st.get("repair_ask") or REPAIR) + ["key"]
    if not keep:
        changed.append(key)
    done.append(key)
    save(app.cfg.data_dir, st)
    if key == "key":
        return _finish_repair(app, st)
    nxt = repair_question(st)
    if not nxt:
        return _finish_repair(app, st)
    return ("Changed." if not keep else "Kept.") + " " + nxt


def _finish_repair(app, st: dict) -> str:
    changed = st.get("repair_changed") or []
    path = config_path(app.cfg.data_dir,
                       getattr(app.cfg, "_loaded_from", ""))
    if changed:
        _patch_config(path, st, changed)
    st["repair"] = False
    st["repair_ask"] = []
    st["repair_done"] = []
    st["repair_changed"] = []
    save(app.cfg.data_dir, st)
    apply_live(app, st)
    app._setup_mode = False
    line = ("Setup done" if not changed else
            "Setup updated: " + ", ".join(changed)) + ". "
    try:
        from . import doctor
        rep = doctor.doctor(app)
        s = rep["summary"]
        line += (f"Self-check: {s['fail']} fail, {s['warn']} warn, "
                 f"{s['ok']} ok. ")
    except Exception:      # noqa: BLE001
        pass
    return line + "Say anything and I will answer for real."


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
