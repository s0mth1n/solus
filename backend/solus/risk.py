"""Tool risk tiers and smart approval.

low     reads and harmless commands: never asked.
medium  changes something reversible or local: asked only in manual mode.
high    hard to undo (force push, installs, rm -r outside scratch, pipes
        to a shell): asked unless the owner set a standing "always" rule.
block   catastrophic (wipe home or root, raw disk writes, fork bombs):
        refused outright, never asked.

Modes (config approval_mode): smart (default), manual (ask for medium and
high), off (only block still applies)."""
import os
import re

LOW, MEDIUM, HIGH, BLOCK = "low", "medium", "high", "block"
CONSENT = "consent"      # unknown binary or wrapper: fail closed, ask
MODES = ("smart", "manual", "off")

_BLOCK = [
    re.compile(r"\brm\s+(-\w+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-\w+\s+)*(/|~|\$HOME|/home|/storage)(\s|/?$|/\*)"),
    re.compile(r"\brm\s+(-\w+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-\w+\s+)*/\*"),
    re.compile(r"\bmkfs"),
    re.compile(r"\bdd\b[^;&|]*\bof=/dev/"),
    re.compile(r">\s*/dev/(sd|nvme|mmcblk|block)"),
    re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:"),
    re.compile(r"\bchmod\s+-R\s+\d+\s+(/|~)(\s|$)"),
    # AN UNBOUNDED ROOT (main 12-12): a recursive delete of everything, or a
    # find that deletes from one. A card asking him to approve this is the
    # product offering him a catastrophe and calling it a choice.
    re.compile(r"\brm\s+(?:-\w+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+"
               r"(?:-\w+\s+)*(?:/\*?|~\/?|\$HOME\/?)(?:\s|;|&|\||$)"),
    re.compile(r"\bfind\s+(?:/|~|\$HOME)(?=\s|/|$)"
               r"[^;&|]*?\s-(?:delete|exec|execdir|ok|okdir)\b"),
    # AN INTERPRETER AROUND A DELETE: nothing legitimate needs to hide a
    # delete from the scanner. Say it plainly and it gets asked about.
    re.compile(r"\b(?:sh|bash|zsh|dash|env|eval)\b[^;&|]*\b(?:sh|bash|zsh|dash)"
               r"\s+-c\s+[\"']?[^;&|]*\brm\b[^;&|]*\s-[a-zA-Z]*[rR]"),
]
_READ_ONLY = re.compile(
    r"^\s*(ls|cat|head|tail|wc|grep|pwd|echo|date|whoami|df|du|"
    r"stat|file|which|uname|uniq|cut|tr|jq|diff|"
    r"git\s+(status|log|diff|show)|python3?\s+--version)\b"
    r"[^;&|><`$]*$")


def _scratch(path: str, data_dir: str) -> bool:
    path = os.path.expanduser(path.strip("'\""))
    if not path or path.startswith("-"):
        return False
    full = os.path.abspath(path) if os.path.isabs(path) else \
        os.path.abspath(os.path.join(data_dir, path))
    roots = [os.path.abspath(data_dir), "/tmp"]
    return any(full == r or full.startswith(r + os.sep) for r in roots)


def _rm_in_scratch(cmd: str, data_dir: str) -> bool:
    """Every target of an rm -r lives under the data dir or /tmp."""
    m = re.search(r"\brm\s+((?:--?[\w-]+\s+)+)(.+)$", cmd)
    if not m or ".." in m.group(2) or re.search(r"[;&|`$]", m.group(2)):
        return False
    targets = m.group(2).split()
    return bool(targets) and all(_scratch(t, data_dir) for t in targets)


_ROOTS = {"/", "/home", "/storage", "/sdcard", "/system", "/data", "/etc",
          "/usr", "/bin", "/root", "~", "$HOME", "${HOME}"}


def _rm_blocked(cmd: str) -> bool:
    """rm -r on a root-like target, however the flags are spelled: long
    flags, "--", //, /./ and a quoted path are normalised first."""
    import posixpath
    import shlex
    try:
        toks = shlex.split(cmd)
    except ValueError:
        toks = cmd.split()
    for i, t in enumerate(toks):
        if os.path.basename(t) != "rm":
            continue
        flags, targets, rec, end = [], [], False, False
        for a in toks[i + 1:]:
            if a in (";", "&&", "||", "|", "&"):
                break
            if end or not a.startswith("-") or a == "-":
                targets.append(a)
            elif a == "--":
                end = True
            else:
                flags.append(a)
                if a == "--recursive" or (not a.startswith("--")
                                          and re.search(r"[rR]", a)):
                    rec = True
        if not rec:
            continue
        if "--no-preserve-root" in flags:
            return True
        for a in targets:
            a = a.strip("'\"")
            if a in ("~", "$HOME", "${HOME}") or a.startswith(("~/*", "$HOME/*")):
                return True
            n = posixpath.normpath(a) if a else a
            if n.startswith("//"):
                n = "/" + n.lstrip("/")
            if n in _ROOTS or posixpath.dirname(n) == "/" and n.endswith("*"):
                return True
            if a.rstrip("/").endswith(("/*", "/.*")) and \
                    posixpath.dirname(n) in _ROOTS:
                return True
    return False



def _read_args_outside(c: str, data_dir: str) -> bool:
    """Any path-like argument (or any of a git verb's output flags) that
    leaves the data dir and /tmp makes a "read-only" command MEDIUM."""
    import shlex
    if re.search(r"--output\b|--ext-diff|--textconv", c):
        return True
    try:
        toks = shlex.split(c)
    except ValueError:
        return True
    for a in toks[1:]:
        if a.startswith("-") and "=" not in a:
            continue
        if "=" in a and a.startswith("-"):
            a = a.split("=", 1)[1]
        if _PATHISH.match(a) and not _scratch(a, data_dir):
            return True
        if ".." in a.split("/"):
            return True
    return False


_INTERP = {"sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3",
           "python2", "node", "perl", "ruby", "php", "lua", "deno", "bun",
           "pwsh", "powershell"}
_NETSEND = {"curl", "wget", "nc", "ncat", "netcat", "socat", "scp",
            "rsync", "sftp", "ftp", "telnet", "http", "httpie"}
_SECRET_PATH = re.compile(
    r"(\.ssh\b|\.(bash|zsh|python|node)_history|\.psql_history|id_(rsa|ed25519|ecdsa|dsa)|\.aws\b|\.gnupg|\.netrc|"
    r"\.npmrc|\.pypirc|\.docker/config|\.kube|/etc/shadow|/etc/sudoers|"
    r"(^|/)\.env(\.|$)|credentials(\.json)?$|\.pem$|\.p12$|\.git-credentials|"
    r"/proc/[^/ ]+/environ|\.vault|telegram\.json|config\.yaml$)")
_ENVDUMP = {"env", "printenv", "export", "set", "declare"}
_DESTRUCT_CODE = re.compile(
    r"(rmtree|os\.(remove|unlink|rmdir|removedirs)|shutil\.move|"
    r"fs\.(rm|rmSync|unlink|rmdirSync|writeFileSync)|rimraf|"
    r"unlink\(|File\.delete|FileUtils\.rm|remove_tree)")


def _words(cmd: str) -> list:
    """Shell words with quoting and backslash-splitting undone: r\\m,
    "r"m and 'rm' all read as rm. Segments split on ; & | and newlines;
    returns a list of (verb-and-args token lists) plus pipe markers."""
    import shlex
    cmd = re.sub(r"\\\n", "", cmd or "")
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|")
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:
        return cmd.split()


def _segments(cmd: str) -> list:
    segs, cur = [], []
    for t in _words(cmd):
        if t and set(t) <= set(";&|") or t == "\n":
            if cur:
                segs.append((cur, t))
            cur = []
        else:
            cur.append(t)
    if cur:
        segs.append((cur, ""))
    return segs


def _subcmds(cmd: str) -> list:
    """Text inside $(...), backticks and -c '...' of a shell word."""
    out = re.findall(r"\$\(([^()]*(?:\([^()]*\)[^()]*)*)\)", cmd or "")
    out += re.findall(r"`([^`]*)`", cmd or "")
    return out


def deep_tier(cmd: str, depth: int = 0) -> str:
    """Tokenised checks that no regex tier catches. Returns HIGH, BLOCK
    or "" (no opinion). Unwraps bash -c / sh -c / eval and $(...)."""
    if depth > 3 or not cmd:
        return ""
    segs = _segments(cmd)
    verbs = [os.path.basename(s[0][0]) for s in segs if s[0]]
    seps = [s[1] for s in segs]
    piped = [i for i, sp in enumerate(seps) if sp == "|"]
    # a pipeline whose later stage is an interpreter: pipe-to-shell,
    # wget|python, base64 -d | sh
    for i in piped:
        nxt = segs[i + 1][0] if i + 1 < len(segs) else []
        v = os.path.basename(nxt[0]) if nxt else ""
        if v in ("sudo", "env", "exec", "nohup", "xargs") and len(nxt) > 1:
            v = os.path.basename(nxt[1])
        if v in _INTERP and not any(
                a in ("--version", "-V", "-h", "--help") for a in nxt):
            return HIGH
    # network send of env or a file, in any stage of the command
    has_net = any(v in _NETSEND for v in verbs)
    if has_net:
        flat = " ".join(" ".join(s[0]) for s in segs)
        if any(v in _ENVDUMP for v in verbs):
            return HIGH
        if re.search(r"(-d|--data\S*|--data-binary|-F|--form|-T|"
                     r"--upload-file|--post-file|--body-file)\s*=?\s*\S*@\S|"
                     r"--upload-file|-T\s+\S", flat):
            return HIGH
        if _SECRET_PATH.search(flat) or "<" in cmd:
            return HIGH
        if "$(" in cmd or "`" in cmd:
            return HIGH               # command output sent out
    for toks, _ in segs:
        if not toks:
            continue
        verb = os.path.basename(toks[0])
        args = toks[1:]
        # eval / source / . of fetched or substituted text
        if verb in ("eval", "source", "."):
            if any(("$(" in a or "`" in a or "<(" in a) for a in args) \
                    or any(v in _NETSEND for v in verbs):
                return HIGH
        # bash <(curl ...) / source <(wget ...): fetched text run as a script
        if verb in _INTERP and any(a.startswith("<(") for a in args):
            return HIGH
        # bash -c "..." : judge the inner script too
        if verb in _INTERP and "-c" in args:
            i = args.index("-c")
            if i + 1 < len(args):
                inner = args[i + 1]
                if re.search(r"\b(curl|wget)\b", inner) and (
                        "|" in inner or "$(" in inner):
                    return HIGH
                t = deep_tier(inner, depth + 1) or \
                    (BLOCK if _rm_blocked(inner) else "")
                if t:
                    return t
        if verb in ("python", "python3", "node", "perl", "ruby", "php") \
                and any(a in ("-c", "-e", "-r", "-E") for a in args):
            code = " ".join(args)
            if _DESTRUCT_CODE.search(code):
                return HIGH
            if _SECRET_PATH.search(code):
                return HIGH
            if re.search(r"\b(urlopen|requests\.(post|put)|"
                         r"http\.client|socket\.|fetch\()", code) and \
                    re.search(r"environ|getenv|process\.env|open\(", code):
                return HIGH
        # reading secrets by path (cat, less, cp, tar, base64 ...)
        if verb not in ("ls", "pwd", "echo", "cd", "mkdir", "touch"):
            if any(_SECRET_PATH.search(a) for a in args):
                return HIGH
        # env dumped into a file or another program
        if verb in _ENVDUMP and not args and verbs.index(verb) in \
                [i for i, sp in enumerate(seps) if sp == "|"]:
            nxt = segs[verbs.index(verb) + 1][0] if \
                verbs.index(verb) + 1 < len(segs) else []
            if nxt and os.path.basename(nxt[0]) not in (
                    "grep", "sort", "wc", "head", "tail", "cut", "less"):
                return HIGH
    for sub in _subcmds(cmd):
        t = deep_tier(sub, depth + 1)
        if t:
            return t
    return ""


_KNOWN_VERBS = {
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "sed",
    "awk", "sort", "uniq", "cut", "tr", "jq", "diff", "cmp", "pwd", "echo",
    "printf", "date", "cd", "mkdir", "touch", "cp", "mv", "tar", "zip",
    "unzip", "gzip", "gunzip", "python", "python3", "node", "pytest", "git",
    "curl", "wget", "sleep", "which", "test", "true", "false", "basename",
    "dirname", "realpath", "stat", "file", "du", "df", "find", "tee", "env",
    "printenv", "whoami", "uname", "hostname", "id", "seq", "expr", "read",
    "npm", "npx", "ffmpeg", "convert", "pdftotext", "pandoc", "sqlite3",
    "base64", "md5sum", "sha256sum", "xxd", "column", "nl", "paste", "rev",
    "xargs", "export", "set", "unset", "cargo", "go", "make", "ps", "top",
    "wait", "type", "yes", "[", "[[", "export", "source", ".", "exit",
}
_WRAPPERS = {"sudo", "doas", "env", "nohup", "timeout", "nice", "ionice",
             "time", "command", "exec", "stdbuf", "setsid", "xargs",
             "sh", "bash", "zsh", "dash", "ksh", "eval", "watch"}


def _unknown_verb(cmd: str, depth: int = 0) -> bool:
    """True when any segment runs a binary that is not on the known list,
    after unwrapping env/sudo/timeout/xargs/sh -c. The strictest segment
    wins: one unknown segment makes the whole command CONSENT."""
    if depth > 3:
        return True
    for toks, _sep in _segments(cmd):
        toks = list(toks)
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks.pop(0)                  # VAR=val prefix
        guard = 0
        while toks and guard < 6:
            guard += 1
            v = os.path.basename(toks[0])
            if v in ("sh", "bash", "zsh", "dash", "ksh") and "-c" in toks:
                i = toks.index("-c")
                if i + 1 < len(toks) and _unknown_verb(toks[i + 1], depth + 1):
                    return True
                toks = []
                break
            if v == "eval":
                if _unknown_verb(" ".join(toks[1:]), depth + 1):
                    return True
                toks = []
                break
            if v in _WRAPPERS and v not in ("sh", "bash", "zsh", "dash",
                                            "ksh"):
                if v in ("sudo", "doas"):
                    return True          # privilege: always a person
                toks = toks[1:]
                while toks and (toks[0].startswith("-")
                                or re.fullmatch(r"\d+[smhd]?", toks[0])
                                or "=" in toks[0].split("/")[-1]):
                    toks = toks[1:]
                continue
            break
        if not toks:
            continue
        verb = os.path.basename(toks[0])
        if verb in ("sh", "bash", "zsh", "dash", "ksh"):
            if len(toks) == 1 or not any(t.startswith("-c") for t in toks):
                if len(toks) > 1:        # script file: its text is unseen
                    return True
            continue
        if verb not in _KNOWN_VERBS:
            return True
    for sub in _subcmds(cmd):
        if _unknown_verb(sub, depth + 1):
            return True
    return False


def classify_shell(cmd: str, high_patterns: list, data_dir: str = "./data"
                   ) -> str:
    c = cmd or ""
    # backslash-split words (r\m -rf) are read as the word they spell
    c_norm = " ".join(_words(c)) if "\\" in c else c
    if c_norm != c and (_rm_blocked(c_norm)
                        or any(p.search(c_norm) for p in _BLOCK)):
        return BLOCK
    if any(p.search(c) for p in _BLOCK) or _rm_blocked(c):
        return BLOCK
    if any(p.search(c) for p in high_patterns):
        if re.search(r"\brm\s+-", c) and _rm_in_scratch(c, data_dir) \
                and not any(p.search(c) for p in high_patterns
                            if "rm" not in p.pattern):
            return MEDIUM         # clearing scratch space is routine
        return HIGH
    if deep_tier(c) == HIGH or (c_norm != c and deep_tier(c_norm) == HIGH):
        return HIGH
    if c_norm != c and any(p.search(c_norm) for p in high_patterns):
        return HIGH
    if _READ_ONLY.match(c):
        if _read_args_outside(c, data_dir):
            return MEDIUM
        return LOW
    if _unknown_verb(c):
        return CONSENT
    return MEDIUM


# a command that reaches one of these reaches the whole device. The ask has
# to have named a folder inside it for the card to be offered at all: a
# proposal to scan the whole disk in reply to "order the usual" is not made
# safer by a warning label (live 12-10)
_BROAD_ROOTS = ("/", "/home", "/root", "/etc", "/usr", "/var", "/opt",
                "/srv", "/mnt", "/media", "/sdcard", "/storage", "~")

# ONE definition: the name was defined twice, an anchored pattern for the
# argument check and an unanchored one for finding paths in prose, and the
# later one won at import for both.  The anchored copy was dead; the argument
# check below relies on match() against this pattern, which anchors itself at
# position 0 through the lookbehind.
_PATHISH = re.compile(r"(?<![\w.$])(~|/[^\s'\";|&)<>,]*)")


def _paths_in(text: str) -> list:
    out = []
    for m in _PATHISH.finditer(str(text or "")):
        p = m.group(1).rstrip(".,:")
        if p and p not in out:
            out.append(p)
    return out


def _under(path: str, root: str) -> bool:
    p, r = os.path.normpath(path), os.path.normpath(root)
    return p == r or p.startswith(r + os.sep)


def outside_the_ask(cmd: str, ask: str, data_dir: str = "./data") -> str:
    """Why this command must not be offered as a card, or "".

    An offered action may only touch what the ask named, and where the ask
    names nothing, only the working folder. Anything broader is not offered
    at all - not with a warning, not with a high-risk label, not with a deny
    button - because a card is a proposal to do the thing (live 12-10: an
    ask of "move it to tomorrow" and "order the usual" was answered with an
    offer to run a whole-disk find)."""
    work = os.path.abspath(str(data_dir or "./data"))
    named = [os.path.expanduser(p) for p in _paths_in(ask)
             if p.startswith("/") or p.startswith("~")]
    for p in _paths_in(cmd):
        if not (p.startswith("/") or p.startswith("~")):
            continue
        full = os.path.expanduser(p)
        if full in _BROAD_ROOTS or full == "":
            # the root itself: only offerable if the ask named a folder under
            # it, and then the command should have named that folder too
            if any(_under(os.path.expanduser(n), full) and n != full
                   for n in named):
                continue
            return (f"it reaches {p}, which is the whole device rather than "
                    "the thing you were asked about")
        if any(_under(full, os.path.expanduser(n)) for n in named):
            continue
        if _under(full, work):
            continue
        return f"it reaches {p}, which the ask did not name"
    return ""


def needs_ask(tier: str, mode: str) -> bool:
    if tier == BLOCK:
        return False              # refused, never asked
    if mode == "off":
        return False
    if mode == "manual":
        return tier in (MEDIUM, HIGH, CONSENT)
    return tier in (HIGH, CONSENT)


_SEL_WORDS = {"pay", "payment", "buy", "purchase", "order", "checkout",
              "delete", "send", "submit", "confirm", "donate", "transfer"}


def _row_label(row: str) -> str:
    m = re.match(r'\s*\[\d+\]\s+\S+\s+"(.*?)"', row or "")
    return m.group(1) if m else ""


def browser_outward(name: str, args: dict, rows: dict | None = None,
                    host: str = "", rows_fresh: bool = True) -> str:
    """A browser step that sends, pays, orders, deletes, submits or uploads:
    returns a short summary for the approval card (with the page host when
    known), or "" for reads and plain navigation. rows maps element
    numbers from the last browser_state to their rows; a click by number
    is judged on that element's label, and one that cannot be resolved is
    treated as outward (B5)."""
    from .phone import classify_label
    on = f" on {host}" if host else ""
    rows = rows or {}
    labels = [_row_label(r) for r in rows.values()]
    if name == "browser_click":
        # judge every way the click can name its target: the text, the
        # label of the numbered element it will really hit, the selector
        label = str(args.get("text") or args.get("label") or "")
        if label:
            hit = classify_label(label)
            if hit:
                return f'Click "{label[:60]}" ({hit[0]}){on}'
        eid = args.get("id")
        if eid not in (None, ""):
            row = rows.get(str(eid))
            if row is None:
                return f"Click element {eid} (not on the last page read){on}"
            rl = _row_label(row)
            hit = classify_label(rl) if rl else None
            if hit:
                return f'Click "{rl[:60]}" ({hit[0]}){on}'
        sel = str(args.get("selector") or "")
        words = {w for w in re.split(r"[^a-z0-9]+", sel.lower()) if w}
        if words & _SEL_WORDS and words & (_SEL_WORDS - {"confirm", "submit"}):
            return f"Click {sel[:60]}{on}"
        if sel and classify_label("", sel):
            return f"Click {sel[:60]}{on}"
        return ""
    if name in ("browser_fill", "browser_type") and args.get("submit"):
        return f"Fill a form and submit it{on}"
    if name == "browser_press":
        key = str(args.get("key", "")).strip().lower()
        if key in ("enter", "return", "numpadenter", "numpad_enter"):
            if not rows or not rows_fresh or any(classify_label(l) for l in labels if l):
                return f"Press Enter in a form that can send or submit{on}"
        return ""
    if name == "browser_upload":
        fn = os.path.basename(str(args.get("path") or "")) or "a file"
        return f"Upload {fn[:60]}{on}"
    return ""
