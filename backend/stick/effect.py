"""What a command will actually do, in his words.

The card used to say "this changes files in your folder" for anything at
medium, which is true of `echo hi > out.txt` and a lie about `ls | foo`.
A sentence is not a tier: it is read off the command itself - the paths it
names, whether it writes, deletes, connects, installs or escalates - so two
commands in the same tier do not get the same line.

describe() returns one sentence, or None when nothing can be said about the
command at all. None is not "safe": the caller cards an unstatable command.
Nothing here ever says a command is safe, and a delete is always named as a
delete, never folded into "changes files".
"""
import os
import re
import shlex

from . import secretpaths
# --- what the sentence is built from -------------------------------------

_VERBS = {
    "read": {"cat", "head", "tail", "less", "more", "bat", "wc", "stat",
             "file", "md5sum", "sha256sum", "strings", "xxd", "od",
             "grep", "rg", "egrep", "fgrep", "sort", "uniq", "cut", "tr",
             "awk", "sed", "jq", "diff", "cmp", "column", "nl", "rev",
             "base64", "md5", "sha1sum", "sha512sum", "iconv", "xxd"},
    "list": {"ls", "tree", "du", "df", "find", "locate", "fd", "pwd"},
    "write": {"cp", "mv", "touch", "mkdir", "tee", "ln", "install",
              "patch", "tar", "unzip", "zip", "gzip", "gunzip"},
    "print": {"echo", "printf", "yes"},
    "quiet": {"cd", "true", "false", "date", "sleep", "which", "basename",
              "dirname", "seq", "test", "[", "export", "unset", "wait",
              "read", "trap", "set", "shift", "exit", "whoami", "uname",
              "id", "ps", "free", "uptime", "hostname", "clear"},
    "delete": {"rm", "rmdir", "unlink", "shred", "truncate", "srm", "wipe"},
    "net": {"curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp",
            "sftp", "rsync", "ftp", "telnet", "http", "httpie", "yt-dlp",
            "ping", "dig", "nslookup", "nmap", "traceroute"},
    "install": {"pip", "pip3", "npm", "yarn", "pnpm", "apt", "apt-get",
                "brew", "cargo", "gem", "go", "pacman", "dnf", "yum",
                "uv"},
    "device": {"adb", "fastboot", "ideviceinstaller"},
    "kill": {"kill", "killall", "pkill"},
    "interp": {"sh", "bash", "zsh", "dash", "ksh", "fish", "python",
               "python3", "python2", "node", "perl", "ruby", "php", "lua",
               "deno", "bun", "pwsh", "powershell", "eval", "source"},
    "git": {"git"},
    "daemon": {"docker", "podman", "nerdctl", "kubectl", "helm", "oc",
               "terraform", "tofu", "gcloud", "aws", "az", "doctl",
               "systemctl", "journalctl"},
    "cron": {"crontab"},
}

# verbs whose job is only to run the next word, not to do anything itself
_WRAPPERS = {"sudo", "doas", "su", "env", "nohup", "time", "nice", "ionice",
             "timeout", "stdbuf", "command", "exec", "xargs", "watch"}

# WHERE A PERSON'S SECRETS LIVE IS NAMED ONCE, in secretpaths.py, and read here
# and by threatscan's key_exposure (12-17). This module asks it whether a command
# reads a file with passwords or keys; the scanner asks it whether a chmod hands
# one of those files to the group or to others. Two lists would drift, and the
# drift is silent in both directions.
_SECRET = secretpaths.SECRET_PATH_RE

_URL_HOST = re.compile(r"https?://([^/\s'\";|&]+)")
_AT_HOST = re.compile(r"(?:[\w.-]+@)([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_BARE_HOST = re.compile(
    r"(?<![\w.-])((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?![\w.-])")
_UPLOAD = re.compile(r"(-d\b|--data|--data-\w+|-F\b|--form|-T\b|--upload-file"
                     r"|--post-file|-X\s*(POST|PUT))")
_SPEND = re.compile(r"(--buy|--purchase|--order|--checkout|\bbuy\b|"
                    r"checkout|purchase)")
# the words a package manager puts between itself and the package: none of
# them is the package name (gate 12-17)
_INSTALL_OPS = {"install", "i", "in", "ci", "add", "reinstall",
                "localinstall", "groupinstall", "sync"}
_REMOVE_OPS = {"remove", "rm", "un", "uninstall", "erase", "purge",
               "autoremove"}
_UPGRADE_OPS = {"upgrade", "up", "update", "dist-upgrade", "full-upgrade",
                "downgrade"}
_QUERY_OPS = {"list", "search", "info", "show", "query", "why", "check",
              "provides", "policy", "repoquery", "help", "version", "clean",
              "installed", "available", "updates", "all"}
_SCRIPT_OPS = {"run", "start", "test", "exec", "create", "init", "pack",
               "link", "publish"}
_INSTALL_SUB = _INSTALL_OPS | _REMOVE_OPS | _UPGRADE_OPS | {"update"}


def _install_op(verb: str, words: list, flags: list) -> str:
    """What this package-manager command does, or "" when it is not a package
    operation at all (gate 12-17).

    A card that calls `dnf list installed` "installs the list package" is
    worse than no sentence: it names a change the command does not make. Only
    a word this table knows is read as an operation, and pacman - which has no
    verb, only the flag -S installs, -R removes, -U upgrades, -Syu upgrades
    the system and -Ss, -Si, -Sl, -Sg and -Sp only read - is read letter by
    letter.
    """
    if verb == "pacman":
        for f in flags:
            if not re.fullmatch(r"-[A-Za-z]+", f):
                continue
            head, rest = f[1].upper(), f[2:]
            if head == "R":
                return "remove"
            if head == "U":
                return "upgrade"
            if head == "Q":
                return "query"
            if head == "S":
                if any(c in rest for c in "silgp"):
                    return "query"
                return "upgrade" if "u" in rest else "install"
        return "install" if words else "query"
    lead = next((w for w in words if w not in _VERBS["install"]), "")
    if lead == "update" and verb in ("apt", "apt-get"):
        return "refresh"          # refreshes the lists, it upgrades nothing
    if lead in _QUERY_OPS:
        return "query"
    if lead in _REMOVE_OPS:
        return "remove"
    if lead in _UPGRADE_OPS:
        return "upgrade"
    if lead in _INSTALL_OPS:
        return "install"
    if verb in ("npm", "yarn", "pnpm") and lead in _SCRIPT_OPS:
        return "script"
    return ""
_DEVICE_VERBS = {"install", "uninstall", "push", "pull", "shell", "reboot",
                 "sideload"}


def _split(cmd: str) -> list:
    """[(words, separator)] with quoting undone; falls back to a plain split."""
    try:
        lex = shlex.shlex(cmd or "", posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return [(w.split(), "") for w in re.split(r"[;&|]", cmd or "")]
    segs, cur = [], []
    for t in toks:
        if t and set(t) <= set(";&|"):
            segs.append((cur, t))
            cur = []
        else:
            cur.append(t)
    if cur:
        segs.append((cur, ""))
    return segs


def _skip_wrappers(words: list) -> tuple:
    """The real verb, plus what was wrapped around it (sudo, env, xargs)."""
    wrapped, i = [], 0
    while i < len(words):
        w = os.path.basename(words[i])
        if "=" in words[i] and not words[i].startswith("-"):
            wrapped.append("env")
            i += 1
            continue
        if w in _WRAPPERS:
            if w in ("sudo", "doas", "su"):
                wrapped.append("escalate")
            i += 1
            # skip the wrapper's own flags and arguments
            while i < len(words) and (words[i].startswith("-") or
                                      (w == "timeout" and
                                       re.fullmatch(r"[\d.]+[smh]?", words[i]))):
                i += 1
            continue
        return w, words[i + 1:], wrapped
    return "", [], wrapped


def paths(cmd: str) -> list:
    """The local paths a command names, with URLs removed first: a URL's
    own path is not a path on this machine."""
    bare = re.sub(r"\w+://\S+", " ", cmd or "")
    seen, out = set(), []
    for p in re.findall(r"(?<![\w.$~])(~?/[^\s'\";|&)<>,]*)", bare):
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _inside(path: str, data_dir: str) -> bool:
    full = os.path.abspath(os.path.expanduser(path))
    root = os.path.abspath(data_dir or ".")
    return full == root or full.startswith(root + os.sep) or \
        full == "/tmp" or full.startswith("/tmp" + os.sep)


def _targets(args: list) -> list:
    return [a for a in args if a and not a.startswith("-")]


def _count_phrase(targets: list, verb: str) -> str:
    """Name the thing where one thing was named, count where several were."""
    if not targets:
        return ""
    if len(targets) == 1:
        return targets[0]
    return "%d %s" % (len(targets), verb)


def _hosts(cmd: str) -> list:
    out = [m.group(1) for m in _URL_HOST.finditer(cmd)]
    out += [m.group(1) for m in _AT_HOST.finditer(cmd)]
    if not out:
        out = [m.group(1) for m in _BARE_HOST.finditer(cmd)]
    seen, uniq = set(), []
    for h in out:
        h = h.split("@")[-1].split(":")[0]
        if h and h not in seen and not h.endswith((".txt", ".sh", ".py",
                                                   ".json", ".csv", ".md")):
            seen.add(h)
            uniq.append(h)
    return uniq


# --- one segment at a time ------------------------------------------------

def cmd_of(args: list) -> str:
    return " ".join(args)


def _segment_effect(words: list, sep: str, data_dir: str,
                    piped: bool = False) -> str:
    verb, args, wrapped = _skip_wrappers(words)
    if not verb:
        return ""
    if "escalate" in wrapped:
        return "runs %s as the administrator" % (verb or "this")
    # redirection is a write whatever the verb is
    redir = [w for w in words if w in (">", ">>", "&>")]
    if redir and verb not in _VERBS["delete"]:
        idx = words.index(redir[0])
        dest = words[idx + 1] if idx + 1 < len(words) else ""
        if dest:
            return ("adds to %s" if redir[0] == ">>" else "writes %s") % dest
    if verb in _VERBS["delete"]:
        t = _targets(args)
        if not t:
            return "deletes files, and the command does not say which"
        name = _count_phrase(t, "files")
        if any(a in ("-r", "-R", "--recursive") or
               (a.startswith("-") and not a.startswith("--") and "r" in a)
               for a in args):
            return "deletes %s and everything in it" % name
        return "deletes %s" % name
    if verb == "find":
        if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir")
               for a in args):
            t = _targets(args)
            return "searches %s and deletes what it finds" % (
                t[0] if t else "your folder")
        return ""
    if verb in _VERBS["print"]:
        words_ = [a for a in args if not a.startswith("-")]
        if not words_:
            return "prints a blank line"
        if "$(" in words_[0] or "`" in words_[0]:
            return "prints what that produces"
        return "prints %s" % words_[0][:40]
    if verb == "cd":
        t = _targets(args)
        return "moves to %s" % (t[0] if t else "your home folder")
    if verb in _VERBS["quiet"]:
        return "does something with no lasting effect"
    if verb in _VERBS["read"]:
        t = _targets(args)
        if verb in ("grep", "rg", "egrep", "fgrep", "sed", "awk", "cut",
                    "tr", "sort", "uniq", "jq", "head", "tail"):
            t = t[1:]                     # the first word is the pattern
        if verb == "sed" and any(a.startswith("-i") or a == "--in-place"
                                 for a in args):
            return "rewrites %s in place" % (
                _count_phrase(t, "files") or "a file")
        if verb == "sort" and any(a.startswith("-o") for a in args):
            return "rewrites a file in sorted order"
        if t and _SECRET.search(" ".join(t)):
            return "reads a file with your passwords or keys"
        if not t:
            return ("reads from the previous step" if piped
                    else "reads from the terminal")
        return "reads %s" % _count_phrase(t, "files")
    if verb in _VERBS["list"]:
        t = _targets(args)
        if not t:
            return "lists what is in your folder"
        return "lists what is in %s" % _count_phrase(t, "places")
    if verb in _VERBS["write"]:
        t = _targets(args)
        if not t:
            return "changes files in your folder"
        return "puts %s in place" % _count_phrase(t, "files")
    if verb == "chmod":
        t = _targets(args)
        who = t[-1] if t else "a file"
        if any(a in ("777", "666", "-R") for a in args):
            return "makes %s readable and writable by anyone" % who
        return "changes who may open %s" % who
    if verb in _VERBS["net"]:
        hosts = _hosts(" ".join([verb] + args))
        host = hosts[0] if hosts else "the network"
        if verb == "nmap":
            t = _targets(args)
            return "scans %s for open ports" % (t[0] if t else host)
        if verb in ("ssh", "sftp", "telnet", "ftp"):
            return "connects to %s and can run things there" % host
        if verb in ("scp", "rsync") and ":" in " ".join(args):
            return "copies files to or from %s" % host
        if _UPLOAD.search(" ".join(args)):
            return "sends something out to %s" % host
        if verb == "yt-dlp":
            return "downloads a video from %s" % host
        return "downloads from %s" % host
    if verb in _VERBS["install"]:
        t = _targets(args)
        # a subcommand is not the package: `uv pip install requests` names uv,
        # then pip, then the thing being installed (main 12-17)
        pkg = [a for a in t if a not in _INSTALL_SUB
               and a not in _VERBS["install"] and not a.startswith("-")]
        words = [a for a in args if not a.startswith("-")]
        flags = [a for a in args if a.startswith("-")]
        op = _install_op(verb, words, flags)
        if op == "query":
            named = [w for w in pkg if w not in _QUERY_OPS]
            if named:
                return "looks up %s in the package index" % named[0]
            return "asks %s about the packages" % verb
        if op == "refresh":
            return "refreshes the package lists"
        if op == "script":
            rest = [w for w in words if w not in _SCRIPT_OPS]
            if words and words[0] == "run" and rest:
                return "runs the %s script" % rest[0]
            return "runs %s" % (rest[0] if rest else "a command of yours")
        if not op:
            # NOT A PACKAGE OPERATION (gate 12-17): `go build`, `cargo test`
            # and `npm audit` are not installs, and calling them one names a
            # change they do not make. Name what runs and claim nothing else.
            sub = next((w for w in words
                        if not w.startswith((".", "/")) and "/" not in w), "")
            return ("runs %s" % " ".join([verb, sub])).strip()
        said = {"install": "installs", "remove": "removes",
                "upgrade": "upgrades"}[op]
        if pkg:
            return "%s the %s package" % (said, pkg[0])
        return "%s software" % said
    if verb in _VERBS["device"]:
        t = _targets(args)
        if verb == "adb" and t and t[0] == "install":
            return "installs %s on the phone" % (t[1] if len(t) > 1 else
                                                 "an app")
        return "changes something on the phone"
    if verb == "settings" and args and args[0] == "put":
        return "changes a phone setting"
    if verb in _VERBS["kill"]:
        t = _targets(args)
        return "stops %s" % (_count_phrase(t, "programs") or "a program")
    if verb == "crontab":
        if "-r" in args:
            return "deletes your whole crontab, so nothing scheduled runs again"
        if "-l" in args:
            return "prints your crontab, the list of scheduled jobs"
        if "-e" in args:
            return "opens your crontab for editing"
        return "changes your crontab"
    if verb == "dd":
        return "writes straight to a disk, bypassing the filesystem"
    if verb == "mkfs":
        return "formats a disk, which erases it"
    if verb == "git":
        sub = args[0] if args else ""
        if sub == "push":
            if any(a in ("--force", "-f", "--force-with-lease")
                   for a in args):
                return "overwrites history on GitHub"
            return "pushes your code to GitHub"
        if sub == "clone":
            hosts = _hosts(cmd_of(args))
            return ("copies a repository from %s into your folder" %
                    (hosts[0] if hosts else "the internet"))
        if sub in ("status", "log", "diff", "show"):
            return "shows you what changed in your code"
        return "works on your code"
    if verb in _VERBS["interp"]:
        rest = [a for a in args if not a.startswith("-")]
        if verb in ("eval", "source") or (rest and rest[0].startswith("-")):
            text = " ".join(rest)
            if text:
                return "runs this script text: %s" % text[:60]
            return "runs script text that is in the command"
        if args and args[0] in ("-c", "-e") and len(args) > 1:
            return "runs the script text in the command: %s" % (
                " ".join(args[1:])[:60])
        if rest:
            return ("runs %s, whose contents are not in the command, so I "
                    "cannot say what it does" % rest[0])
        if piped:
            return "runs it"          # the stage before this one is the input
        return "starts %s and waits for you to type at it" % verb
    if verb in _VERBS["daemon"]:
        return _daemon_sentence(verb, args)
    if _SPEND.search(" ".join(args)):
        return "may spend money"
    return ""


def _daemon_sentence(verb: str, args: list) -> str:
    sub = next((a for a in args if not a.startswith("-")), "")
    what = {
        "docker": "containers", "podman": "containers",
        "nerdctl": "containers", "kubectl": "the cluster",
        "helm": "the cluster", "oc": "the cluster",
        "terraform": "your infrastructure", "tofu": "your infrastructure",
        "gcloud": "your Google Cloud account", "aws": "your AWS account",
        "az": "your Azure account", "doctl": "your DigitalOcean account",
        "systemctl": "services on this machine",
        "journalctl": "this machine's logs",
    }.get(verb, "another program")
    if sub == "plan":
        return ("shows what %s would change in %s, and reaches its providers "
                "to find out" % (verb, what))
    if sub in ("get", "list", "ps", "show", "describe", "logs", "status"):
        return "asks %s for a list of %s" % (verb, what)
    if sub in ("apply", "delete", "rm", "remove", "destroy", "down", "stop",
               "kill", "restart"):
        return "changes %s through %s" % (what, verb)
    if sub in ("exec", "run", "apply"):
        return "runs something inside %s" % what
    return "talks to %s" % verb


# --- the whole command ----------------------------------------------------

def describe(cmd: str, data_dir: str = "") -> str | None:
    """One sentence about what this command will do, or None if nothing
    about it can be stated. None is carded by the caller: unstatable is
    not safe."""
    c = (cmd or "").strip()
    if not c:
        return None
    segs = _split(c)
    parts, piped_unknown, prev = [], None, ""
    inner = re.findall(r"\$\(([^()]*(?:\([^()]*\)[^()]*)*)\)", c)
    inner += re.findall(r"`([^`]*)`", c)
    for sub in inner:
        piece = _segment_effect(_split(sub)[0][0] if _split(sub) else [],
                                "", data_dir)
        if piece and "no lasting effect" not in piece:
            parts.append("first " + piece)
    for words, sep in segs:
        if not words:
            prev = sep or prev
            continue
        piece = _segment_effect(words, sep, data_dir, piped=(prev == "|"))
        verb, _, _ = _skip_wrappers(words)
        if not piece:
            if verb and verb not in _VERBS["interp"]:
                # a program nothing here can read: name it rather than
                # guess, and say what is not known
                piece = ("runs %s, which I don't recognise, so I cannot say "
                         "what it does" % verb)
                if piped_unknown is None and sep == "|":
                    piped_unknown = verb
            elif not verb:
                continue
            else:
                continue
        if parts and piece == parts[-1]:
            prev = sep or prev
            continue
        parts.append(piece)
        prev = sep or prev
    if not parts:
        return None
    # a pipeline: say what the earlier stage feeds
    joined = parts[0] if len(parts) == 1 else \
        ", then ".join(parts[:2]) + (
            (" and %d more step%s" % (len(parts) - 2,
                                      "" if len(parts) == 3 else "s"))
            if len(parts) > 2 else "")
    # where it happens, when the sentence does not already say
    outside = [p for p in paths(c) if not _inside(p, data_dir)]
    said_it = ("outside" in joined or "your folder" in joined or
               "passwords or keys" in joined or "disk" in joined)
    outside = [p for p in outside if p not in joined]
    if outside and not said_it and not re.search(r"\.example", joined):
        joined += " (outside your folder: %s)" % outside[0]
    return joined
