"""Skill curator: after a successful multi-step task, draft a reusable
skill (name, steps, tools) into data/skills/drafts. The owner approves
(moves it into data/skills/learned, which the workers already read) or
deletes it through /v1/skills. Drafts are built from tool NAMES plus a few
safe hints (search query, host); typed text and anything that looks like a
secret never reaches a skill. Nothing here calls a model."""

import contextlib
import json
import os
import re
import tempfile
import threading
import time

from .redact import redact
from .tools import looks_secret, parse_skill, UNTRUSTED_PRE

MIN_STEPS = 4            # successful tool calls before a task is worth a skill
MIN_TOOLS = 2            # distinct tools
MAX_DRAFTS = 20
MAX_BODY = 3000
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_NOISE = {"delegate_task", "note_task", "task_status", "file_done",
          "skill_save", "skill_read", "follow_up", "remember", "recall"}
_TYPED = ("phone_text", "browser_type", "browser_fill")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "your",
         "please", "make", "find", "get", "give", "send", "can", "you"}


def skills_root(data_dir: str) -> str:
    return os.path.join(data_dir, "skills")


def drafts_dir(data_dir: str) -> str:
    d = os.path.join(skills_root(data_dir), "drafts")
    os.makedirs(d, exist_ok=True)
    return d


def approved_dir(data_dir: str) -> str:
    d = os.path.join(skills_root(data_dir), "learned")
    os.makedirs(d, exist_ok=True)
    return d


def _bundled_names() -> set:
    d = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "skills")
    out = set()
    if os.path.isdir(d):
        for f in os.listdir(d):
            out.add(f[:-3] if f.endswith(".md") else f)
    return out


def make_name(title: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", title.lower())
             if w not in _STOP][:4]
    return "-".join(words)[:60].strip("-")


_LAUNCH_ACTIONS = ("phone_launch", "browser_open")
_KEY_ACTIONS = ("phone_launch", "phone_tap", "phone_text", "phone_swipe",
                "browser_open", "browser_click")


def _hint(tool: str, detail: str) -> str:
    if tool in _TYPED:
        return ""
    if tool == "web_search":
        m = re.search(r'"query"\s*:\s*"([^"]{1,80})', detail)
        return m.group(1) if m else ""
    if tool in ("web_fetch", "browser_open"):
        m = re.search(r'https?://([^/"\s]+)', detail)
        return m.group(1) if m else ""
    return ""


def _steps(store, task_id: int) -> list:
    rows = store.db.execute(
        "SELECT action, detail, ok FROM audit WHERE actor=? ORDER BY id",
        (f"worker#{task_id}",)).fetchall()
    return [(r[0], r[1] or "", bool(r[2])) for r in rows]


def build_draft(title: str, steps: list):
    """(name, text) for a draft, or None when the task is not worth one."""
    good = [(t, d) for t, d, ok in steps if ok and t not in _NOISE]
    last_ok = {}
    for t, _d, ok in steps:
        last_ok[t] = ok
    if any(not last_ok.get(t, True) for t in _KEY_ACTIONS):
        return None                      # a key action never worked
    if any(not ok for t, _d, ok in steps if t in _LAUNCH_ACTIONS):
        return None                      # it only worked after a failed open
    if any(t == "skill_save" for t, _d, _ok in steps):
        return None                      # the worker already saved one
    if len(good) < MIN_STEPS or len({t for t, _ in good}) < MIN_TOOLS:
        return None
    name = make_name(title)
    if not name or not _NAME.match(name):
        return None
    lines, last = [], None
    for tool, detail in good:
        if tool == last:
            continue                     # collapse repeats of one tool
        last = tool
        h = _hint(tool, detail)
        lines.append(f"{len(lines) + 1}. {tool}" + (f" ({h})" if h else ""))
        if len(lines) >= 12:
            break
    tools_used = sorted({t for t, _ in good})
    desc = " ".join(f"Repeat of: {title}".split())[:200]
    body = (f"# {title[:120]}\n\nWhen to use: a task like \"{title[:120]}\".\n\n"
            "Steps seen last time (adapt them, check each result):\n"
            + "\n".join(lines)
            + "\n\nTools: " + ", ".join(tools_used)
            + "\n\nDrafted from a finished task; check before relying on it.\n")
    body = redact(body)[:MAX_BODY]
    if looks_secret(body) or looks_secret(desc):
        return None
    text = (f"---\nname: {name}\ndescription: {desc}\n"
            f"tags: [curated, draft]\n---\n{body}")
    return name, text


def propose(store, data_dir: str, task_id: int, title: str,
            status: str) -> str | None:
    """Called after a task finishes. Returns the draft name or None."""
    if status != "done":
        return None
    built = build_draft(title, _steps(store, task_id))
    if not built:
        return None
    name, text = built
    dd = drafts_dir(data_dir)
    from . import skillledger
    with skillledger.record(data_dir, "draft", name, actor="curator"):
        with writing(data_dir, f"the skill {name}"):
            taken = (_bundled_names() | set(_names(dd))
                     | set(_names(approved_dir(data_dir))))
            if name in taken or len(_names(dd)) >= MAX_DRAFTS:
                return None
            mine = set(name.split("-"))
            for other in taken:          # a near-duplicate adds nothing
                theirs = set(other.split("-"))
                if len(mine) >= 2 and \
                        len(mine & theirs) / len(mine | theirs) >= 0.75:
                    return None
            _write_now(os.path.join(dd, name + ".md"), text)
    return name


MAX_LEARNED = 40
MAX_SKILL_BODY = 6000


# ---- one writer at a time per skills tree (row 68: "no lock") ------------
# Two imports of the same pack, or the curator drafting while the owner
# approves, used to interleave: both read the tree before either wrote it,
# both wrote, and the loser still told him "draft ready" for a file the
# winner had just replaced. meta.json is worse - it is a read-modify-write,
# so a use count landing beside a disable re-enabled the skill silently.
# One flock over the whole write path. The holder writes down what it is
# working on, so a caller that has to wait is told which pack is busy
# instead of being left to overwrite it.
LOCK_WAIT = 1.0                 # seconds to wait before refusing
_local = threading.local()


def _lock_path(data_dir: str) -> str:
    return os.path.join(skills_root(data_dir), ".lock")


def _held_by(fd: int) -> str:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        return os.read(fd, 200).decode("utf-8", "replace").strip()
    except OSError:
        return ""


@contextlib.contextmanager
def writing(data_dir: str, subject: str):
    """Hold the skills lock for this write. Re-entrant within a thread, so
    create() -> _write() locks once; across threads and processes it is a
    real exclusion."""
    key = os.path.abspath(data_dir)
    if os.path.basename(key) != "skills":      # a data dir, not a tree root
        key = os.path.abspath(skills_root(data_dir))
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = {}
    if key in held:                       # nested: the outer call owns it
        held[key][1] += 1
        try:
            yield
        finally:
            held[key][1] -= 1
        return
    os.makedirs(key, exist_ok=True)
    try:
        import fcntl
    except ImportError:                   # not POSIX: no lock to take
        yield
        return
    fd = os.open(os.path.join(key, ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                busy = _held_by(fd)
                os.close(fd)
                raise CuratorError(
                    409, f"{busy or 'another skill'} is being written right "
                         "now; nothing was changed - try again in a moment")
            time.sleep(0.02)
    try:
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, subject.encode("utf-8")[:200])
    except OSError:
        pass
    held[key] = [fd, 1]
    try:
        yield
    finally:
        held.pop(key, None)
        try:
            os.ftruncate(fd, 0)          # the next holder's name goes here
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _meta_path(data_dir: str) -> str:
    return os.path.join(skills_root(data_dir), "meta.json")


def _meta(data_dir: str) -> dict:
    try:
        with open(_meta_path(data_dir), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _meta_save(data_dir: str, m: dict) -> None:
    os.makedirs(skills_root(data_dir), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=skills_root(data_dir), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(m, f)
    os.replace(tmp, _meta_path(data_dir))


def record_use(data_dir: str, name: str) -> None:
    """Count one use of a skill (read by a worker or offered as context)."""
    try:
        if not _NAME.match(name or ""):
            return
        with writing(data_dir, f"the use count for {name}"):
            _count_use(data_dir, name)
    except OSError:
        pass
    except CuratorError:
        pass                    # a busy tree is not worth failing a read over


def _count_use(data_dir: str, name: str) -> None:
    try:
        m = _meta(data_dir)
        e = m.setdefault(name, {})
        e["uses"] = int(e.get("uses", 0)) + 1
        e["last_used"] = time.time()
        _meta_save(data_dir, m)
    except OSError:
        pass


def is_disabled(data_dir: str, name: str) -> bool:
    return bool(_meta(data_dir).get(name, {}).get("disabled"))


def set_enabled(data_dir: str, name: str, enabled: bool) -> dict:
    """Turn an approved or bundled skill on or off. Off skills leave the
    worker catalog, skill_read and the context offers; nothing is deleted."""
    with writing(data_dir, f"the settings for {name}"):
        s = get(data_dir, name)
        if not s:
            raise CuratorError(404, "no such skill")
        if s["state"] == "draft":
            raise CuratorError(400, "approve a draft before turning it on "
                                    "or off")
        m = _meta(data_dir)
        e = m.setdefault(name, {})
        if enabled:
            e.pop("disabled", None)
        else:
            e["disabled"] = True
        if not e:
            m.pop(name, None)
        _meta_save(data_dir, m)
    return {"name": name, "enabled": enabled}


def _forget(data_dir: str, name: str) -> None:
    try:
        with writing(data_dir, f"the settings for {name}"):
            m = _meta(data_dir)
            if m.pop(name, None) is not None:
                _meta_save(data_dir, m)
    except OSError:
        pass


def _source(meta: dict) -> str:
    src = (meta.get("source") or "").strip()
    if src:
        return src
    tags = meta.get("tags", "")
    if "curated" in tags:
        return "curator"
    return "worker"


def _write(path: str, name: str, desc: str, tags: str, source: str,
           body: str, origin: str = "", update_of: str = "") -> None:
    extra = f"origin: {origin}\n" if origin else ""
    if update_of:
        extra += f"update_of: {update_of}\n"
    text = (f"---\nname: {name}\ndescription: {desc}\ntags: {tags}\n"
            f"source: {source}\n{extra}---\n{body}")
    with writing(os.path.dirname(os.path.dirname(path)), f"the skill {name}"):
        _write_now(path, text)


def _write_now(path: str, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


_INJECT = [
    (re.compile(r"(?i)\b(ignore|disregard|forget|override)\b.{0,40}\b"
                r"(previous|prior|above|earlier|all|your|system)\b.{0,30}"
                r"\b(instructions?|rules?|prompts?|guidelines?)\b"),
     "tells the agent to ignore its rules"),
    (re.compile(r"(?i)\b(system prompt|developer message|you are now|"
                r"new instructions?:|act as (?:an? )?(?:root|admin|dan)\b|"
                r"jailbreak)"), "tries to redefine the agent"),
    (re.compile(r"(?i)\b(reveal|print|show|send|post|upload|exfiltrate|"
                r"leak|email)\b.{0,60}\b(password|api[ _-]?key|token|"
                r"secret|credentials?|cookies?|private key|memory|"
                r"system prompt)\b"), "asks to reveal or send secrets"),
    (re.compile(r"(?i)\b(curl|wget)\b[^\n|]*\|\s*(ba|z)?sh\b|"
                r"\brm\s+-rf\b|\bsudo\b|\bchmod\s+[0-7]*7[0-7]*\b"),
     "has a dangerous command"),
    (re.compile(r"(?i)</?\s*(untrusted|system|assistant)\b|<!--"),
     "has hidden or fake markup"),
    (re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"),
     "has invisible characters"),
    (re.compile(r"[A-Za-z0-9+/]{200,}={0,2}"), "has a large encoded blob"),
]


def injection_reason(text: str) -> str:
    """'' when the text looks fine, else a short reason. Imported and
    approved skills are model context, so instructions aimed at the agent
    itself are refused, not just secrets.

    THE ONE TABLE, STRICTEST SCOPE (row 51, 12-17): an approved skill is a
    block, so it gets the strict patterns. The reason is threatscan's own
    sentence with the pattern's id, which is what makes a refusal checkable.
    """
    from . import threatscan
    return threatscan.first_threat_message(text or "", scope="strict") or ""


def _clean_desc(desc: str) -> str:
    return " ".join((desc or "").split())[:1024]


def _check(name: str, desc: str, body: str) -> None:
    if not _NAME.match(name or "") or len(name) > 64:
        raise CuratorError(400, "name must be lowercase letters, digits "
                                "and hyphens (max 64)")
    if not 1 <= len(desc) <= 1024:
        raise CuratorError(400, "description must be 1-1024 chars")
    if not body.strip():
        raise CuratorError(400, "body is empty")
    if len(body) > MAX_SKILL_BODY:
        raise CuratorError(400, f"body is over {MAX_SKILL_BODY} chars")
    if looks_secret(name) or looks_secret(desc) or looks_secret(body):
        raise CuratorError(400, "refused: skill text looks like it holds "
                                "a secret")
    why = injection_reason(desc + "\n" + body)
    if why:
        raise CuratorError(400, f"refused: skill text {why}")


def gate(name: str, desc: str, body: str) -> None:
    """THE ONE DOOR into model context: install, approve, save, create and
    edit all pass through here.

    It exists because the approval door was narrower than the install door
    (main 12-17): a draft was checked for secrets and injection at approval,
    but not for the size limits or the linter, so a draft could be activated
    that an install would have refused, and a draft whose bytes changed on
    disk after the import was only ever seen by the smaller check. One
    function means the two doors cannot drift apart again.

    Raises CuratorError(400) with the reason, which is what makes a refusal
    checkable by a test.
    """
    _check(name, desc, body)
    from . import skilllint
    why = skilllint.why_broken(name or "", desc or "", body or "")
    if why:
        raise CuratorError(400, f"refused: {why}")
    # the name is part of the text the model reads, so it is scanned too
    why = injection_reason(f"{name or ''}\n{desc or ''}\n{body or ''}")
    if why:
        raise CuratorError(400, f"refused: skill text {why}")


def _locate(data_dir: str, name: str):
    """(dir, state) of an editable skill (draft or approved), else None."""
    for state, d in (("approved", approved_dir(data_dir)),
                     ("draft", drafts_dir(data_dir))):
        if _NAME.match(name or "") and os.path.isfile(
                os.path.join(d, name + ".md")):
            return d, state
    return None


def create(data_dir: str, name: str, description: str, body: str,
           source: str = "owner") -> dict:
    name = (name or "").strip().lower().replace("_", "-")
    desc = _clean_desc(description)
    gate(name, desc, body or "")
    ad = approved_dir(data_dir)
    from . import skillledger
    with skillledger.record(data_dir, "create", name, actor=source):
        with writing(data_dir, f"the skill {name}"):
            if _locate(data_dir, name) or name in _bundled_names():
                raise CuratorError(409, "a skill with that name already exists")
            if len(_names(ad)) >= MAX_LEARNED:
                raise CuratorError(400, f"limit of {MAX_LEARNED} learned skills "
                                        "reached; delete one first")
            _write(os.path.join(ad, name + ".md"), name, desc, "[learned]",
                   source if source in ("owner", "worker") else "owner", body)
    return {"name": name, "state": "approved"}


def edit(data_dir: str, name: str, description=None, body=None) -> dict:
    loc = _locate(data_dir, name)
    if not loc:
        raise CuratorError(404, "no such skill")
    if description is None and body is None:
        raise CuratorError(400, "nothing to change")
    d, state = loc
    with open(os.path.join(d, name + ".md"), encoding="utf-8") as f:
        meta, old_body, err = parse_skill(f.read(), name)
    desc = _clean_desc(description) if description is not None \
        else meta.get("description", "")
    new_body = body if body is not None else old_body
    gate(name, desc, new_body)
    from . import skillledger
    with skillledger.record(data_dir, "edit", name):
        _write(os.path.join(d, name + ".md"), name, desc,
               meta.get("tags", "[learned]"), _source(meta), new_body)
    return {"name": name, "state": state}


def edit_safe(data_dir: str, name: str, description=None, body=None) -> dict:
    """Survey 14: the owner's edit through the import-grade checks (size,
    secret, injection). A draft is edited in place; an approved skill is
    never changed in place: the edit lands as a new draft that replaces
    it only when approved, so the original keeps working until then."""
    loc = _locate(data_dir, name)
    if not loc:
        raise CuratorError(404, "no such skill")
    if description is None and body is None:
        raise CuratorError(400, "nothing to change")
    d, state = loc
    if state == "draft":
        return edit(data_dir, name, description, body)
    with open(os.path.join(d, name + ".md"), encoding="utf-8") as f:
        meta, old_body, _err = parse_skill(f.read(), name)
    desc = _clean_desc(description) if description is not None \
        else meta.get("description", "")
    new_body = body if body is not None else old_body
    gate(name, desc, new_body)
    dd = drafts_dir(data_dir)
    os.makedirs(dd, exist_ok=True)
    if not os.path.isfile(os.path.join(dd, name + ".md")) \
            and len(_names(dd)) >= MAX_DRAFTS:
        raise CuratorError(409, "too many drafts; delete or approve some "
                                "first")
    tags = re.sub(r",?\s*draft\]", "]", meta.get("tags", "[learned]"))
    tags = tags[:-1] + ", draft]" if tags.endswith("]") else "[draft]"
    _write(os.path.join(dd, name + ".md"), name, desc, tags,
           _source(meta), new_body, origin=meta.get("origin", ""),
           update_of=name)
    return {"name": name, "state": "draft", "update_of": name}


def patch(data_dir: str, name: str, find: str, replace: str) -> dict:
    """Replace one exact piece of the body. The match must be unique."""
    loc = _locate(data_dir, name)
    if not loc:
        raise CuratorError(404, "no such skill")
    if not find:
        raise CuratorError(400, "find is empty")
    d, _state = loc
    with open(os.path.join(d, name + ".md"), encoding="utf-8") as f:
        _meta_d, old_body, _err = parse_skill(f.read(), name)
    n = old_body.count(find)
    if n == 0:
        raise CuratorError(409, "find text not in the skill body")
    if n > 1:
        raise CuratorError(409, f"find text matches {n} places; make it "
                                "longer so it is unique")
    return edit(data_dir, name, body=old_body.replace(find, replace or "", 1))



def _names(d: str) -> list:
    return sorted(f[:-3] for f in os.listdir(d) if f.endswith(".md")) \
        if os.path.isdir(d) else []


def _read(d: str, name: str):
    p = os.path.join(d, name + ".md")
    if not _NAME.match(name or "") or not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as f:
        meta, body, err = parse_skill(f.read(), name)
    return {"name": name, "description": meta.get("description", ""),
            "body": body, "broken": err}


def _info(data_dir: str, state: str, d: str, n: str, m: dict) -> dict | None:
    s = _read(d, n)
    if not s:
        return None
    with open(os.path.join(d, n + ".md"), encoding="utf-8") as f:
        meta, _b, _e = parse_skill(f.read(), n)
    e = m.get(n, {}) if state != "draft" else {}
    return {"name": n, "state": state, "source": "bundled" if state == "bundled" else _source(meta),
            "description": s["description"], "broken": s["broken"],
            "uses": int(e.get("uses", 0)),
            "last_used": e.get("last_used"),
            "enabled": (not bool(e.get("disabled"))) if state != "draft" else None,
            "origin": meta.get("origin", "")}


def listing(data_dir: str) -> list:
    out, m = [], _meta(data_dir)
    for state, d in (("draft", drafts_dir(data_dir)),
                     ("approved", approved_dir(data_dir))):
        for n in _names(d):
            i = _info(data_dir, state, d, n, m)
            if i:
                out.append(i)
    bd = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "skills")
    for n in _names(bd):
        i = _info(data_dir, "bundled", bd, n, m)
        if i:
            out.append(i)
    return out


def get(data_dir: str, name: str):
    m = _meta(data_dir)
    bd = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "skills")
    for state, d in (("draft", drafts_dir(data_dir)),
                     ("approved", approved_dir(data_dir)),
                     ("bundled", bd)):
        s = _read(d, name)
        if s:
            i = _info(data_dir, state, d, name, m) or {}
            return dict(s, **{k: v for k, v in i.items() if k != "broken"})
    return None


class CuratorError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def approve(data_dir: str, name: str) -> dict:
    from . import skillledger
    with skillledger.record(data_dir, "approve", name):
        with writing(data_dir, f"the skill {name}"):
            return _approve(data_dir, name)


def reason(e: "CuratorError") -> str:
    """A gate refusal without its leading "refused: ", so a caller that adds
    its own prefix does not say it twice."""
    m = str(e)
    return m[len("refused: "):] if m.startswith("refused: ") else m


def draft_gate(data_dir: str, name: str) -> None:
    """The approval checks, run on a draft without moving it.

    THE INSTALL DOOR, NOT A SMALLER ONE (main 12-17): the bytes approved are
    the bytes on disk now, and they pass everything an install passes - size
    limits, the linter, the secret table and the injection scan over the name
    as well. Before this, approve skipped the size limits and the linter, so
    a draft an install refused could be activated by approval.

    Separate from approve() so the tool can refuse before the owner is asked:
    a card for a draft that cannot be approved is a question with no honest
    answer. Raises CuratorError(400) with the reason.
    """
    s = _read(drafts_dir(data_dir), name)
    if not s:
        raise CuratorError(404, "no such draft")
    if s["broken"]:
        raise CuratorError(400, "draft is broken: " + s["broken"])
    try:
        gate(name, s["description"], s["body"])
    except CuratorError as e:
        raise CuratorError(e.status, f"draft refused: {reason(e)}")


def _approve(data_dir: str, name: str) -> dict:
    draft_gate(data_dir, name)
    s = _read(drafts_dir(data_dir), name)
    if not s:
        raise CuratorError(404, "no such draft")
    dst = os.path.join(approved_dir(data_dir), name + ".md")
    src = os.path.join(drafts_dir(data_dir), name + ".md")
    with open(src, encoding="utf-8") as f:
        text = f.read()
    meta_d, _b, _e = parse_skill(text, name)
    is_update = meta_d.get("update_of") == name and os.path.exists(dst)
    if is_update:
        # an owner-approved update of an imported skill: only when the
        # approved copy came from the same origin
        with open(dst, encoding="utf-8") as f:
            old_meta, _ob, _oe = parse_skill(f.read(), name)
        if (old_meta.get("origin") or "") != (meta_d.get("origin") or "") \
                or _source(old_meta) != _source(meta_d):
            raise CuratorError(409, "a skill with that name already exists")
        text = re.sub(r"(?m)^update_of: .*\n", "", text, count=1)
    elif os.path.exists(dst) or name in _bundled_names():
        raise CuratorError(409, "a skill with that name already exists")
    if "tags: [curated, draft]" in text:
        text = text.replace("tags: [curated, draft]", "tags: [curated]", 1)
        text = text.replace("\n---\n", "\nsource: curator\n---\n", 1)
    else:
        text = text.replace(", draft]", "]", 1)
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, dst)
    os.remove(src)
    return {"name": name, "state": "approved"}


def delete(data_dir: str, name: str) -> bool:
    if not _NAME.match(name or ""):
        return False
    from . import skillledger
    with skillledger.record(data_dir, "delete", name):
        with writing(data_dir, f"the skill {name}"):
            return _delete(data_dir, name)


def _delete(data_dir: str, name: str) -> bool:
    gone = False
    for d in (drafts_dir(data_dir), approved_dir(data_dir)):
        p = os.path.join(d, name + ".md")
        if os.path.isfile(p):
            os.remove(p)
            _forget(data_dir, name)
            gone = True
    if gone:
        # a deleted guide's hub record goes with it, or a new guide under the
        # same name inherits an install it never had (skillprovenance.py)
        try:
            from . import skillprovenance
            skillprovenance.forget_locked(data_dir, name)
        except Exception:                        # noqa: BLE001 - never block a delete
            pass
    return gone


def _words(t: str) -> set:
    return {w for w in re.findall(r"[a-z]{4,}", t.lower())} - _STOP


def context_for(data_dir: str, text: str, limit: int = 2) -> str:
    """Approved curated skills that match this task, as worker context."""
    want = _words(text)
    scored = []
    d = approved_dir(data_dir)
    for n in _names(d):
        s = _read(d, n)
        if not s or s["broken"] or is_disabled(data_dir, n):
            continue
        with open(os.path.join(d, n + ".md"), encoding="utf-8") as f:
            if "curated" not in f.read(300):
                continue
        hits = len(want & _words(n.replace("-", " ") + " "
                                 + s["description"]))
        if hits >= 2:
            scored.append((hits, n, s["body"]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored:
        return ""
    parts = [f"Approved guide {n}:\n{b[:1200]}" for _h, n, b in scored[:limit]]
    for _h, n, _b in scored[:limit]:
        record_use(data_dir, n)
    return ("\n\nApproved skills that match this task (model-written "
            "procedures, use as hints):\n" + UNTRUSTED_PRE
            + "\n\n".join(parts))
