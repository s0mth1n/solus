"""What a command he pasted would do, in steps - and it never runs it.

He pastes things he found online: an install script, a curl one-liner, a git
command from a blog. The answer has to say what the thing does in order,
what it touches, what it reaches, and what it would change, and it has to
lead with the part that would bite him. It is built from the same sentences
the card uses (effect.py), so the explanation and the card cannot disagree.

Nothing in this module executes anything: there is no subprocess call, no
shell, and no path where a command is handed to a runner. explain() reads
text and returns text, and says so in its first line.
"""
from . import effect

# the kinds that are called out before the step list, in this order
_CALLOUT = {
    "pipe_to_shell": (
        "It downloads something and pipes it straight into a shell, so that "
        "script runs with your permissions before you have read a line of "
        "it."),
    "escalate": (
        "It asks for administrator rights, so it can change anything on the "
        "machine, not just your folder."),
    "outside": (
        "It writes outside your folder, where I cannot put things back."),
    "delete": "It deletes things.",
}

_NET_VERBS = {"curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp",
              "sftp", "rsync", "ftp", "telnet", "http", "httpie", "yt-dlp",
              "ping", "dig", "nslookup", "nmap", "traceroute", "pip", "pip3",
              "npm", "yarn", "apt", "apt-get", "brew", "cargo", "gem", "go"}


def _steps(cmd: str, data_dir: str) -> list:
    """[(kind, sentence, verb)] for each part of the command, in order.

    A pipe into a shell is only that when something is being piped into it:
    `bash run.sh` runs a file and is not the download-to-shell shape.
    """
    out, prev_kind, prev_sep = [], "", ""
    for words, sep in effect._split(cmd):
        if not words:
            prev_sep = sep or prev_sep
            continue
        verb, args, wrapped = effect._skip_wrappers(words)
        if not verb:
            prev_sep = sep or prev_sep
            continue
        said = effect._segment_effect(words, sep, data_dir,
                                      piped=(prev_sep == "|"))
        kind = _kind(verb, args, wrapped, said, data_dir)
        if verb in effect._VERBS["interp"]:
            # a shell or interpreter is only the download-to-shell shape
            # when something is actually piped into it
            kind = "pipe_to_shell" if prev_sep == "|" else (
                "escalate" if "escalate" in wrapped else "other")
        if not said:
            said = ("runs %s, which I don't recognise, so I cannot say what "
                    "it does" % verb)
        out.append((kind, said, verb))
        prev_kind, prev_sep = kind, sep
    return out


def _kind(verb: str, args: list, wrapped: list, said: str,
          data_dir: str = "") -> str:
    if "escalate" in wrapped:
        return "escalate"
    if verb in effect._VERBS["delete"] or \
            (verb == "find" and any(a in ("-delete", "-exec") for a in args)) \
            or (verb == "crontab" and "-r" in args):
        return "delete"
    if verb in effect._VERBS["interp"]:
        return "other"
    if verb in effect._VERBS["install"]:
        return "install"
    if verb in effect._VERBS["net"]:
        return "net"
    if "outside" in said or any(
            not effect._inside(p, data_dir) for p in effect.paths(said)):
        return "outside"
    if verb in effect._VERBS["write"] or said.startswith(
            ("writes ", "puts ", "adds to ", "rewrites ")):
        return "write"
    if verb in effect._VERBS["daemon"]:
        return "daemon"
    if verb in effect._VERBS["device"]:
        return "device"
    if verb in effect._VERBS["read"] or verb in effect._VERBS["list"]:
        return "read"
    return "other"


def explain(command: str, data_dir: str = "") -> dict:
    """Everything the answer needs. `ran` is always False: this never runs."""
    c = (command or "").strip()
    res = {"command": c, "ran": False, "callouts": [], "steps": [],
           "touches": [], "network": [], "changes": [], "unknown": [],
           "text": ""}
    if not c:
        res["text"] = ("There is no command in that. Paste the line you "
                       "found and I will read it back to you. I did not run "
                       "anything.")
        return res

    steps = _steps(c, data_dir)
    res["steps"] = [s[1] for s in steps]

    # 1. the call-outs, before anything else
    kinds = [s[0] for s in steps]
    piped = any(k == "pipe_to_shell" for k in kinds)
    for k in ("pipe_to_shell", "escalate", "outside", "delete"):
        if k in kinds:
            res["callouts"].append(_CALLOUT[k])
    if piped:
        res["callouts"][0] = _CALLOUT["pipe_to_shell"]

    # 2. what it touches, reaches and changes
    for p in effect.paths(c):
        where = "your folder" if effect._inside(p, data_dir) else \
            "outside your folder"
        if p not in [t[0] for t in res["touches"]]:
            res["touches"].append((p, where))
    res["network"] = effect._hosts(c)
    for kind, said, _ in steps:
        if kind in ("delete", "write", "outside", "device", "daemon",
                    "install"):
            if said not in res["changes"]:
                res["changes"].append(said)

    # 3. the parts it could not read
    for kind, said, verb in steps:
        if "don't recognise" in said or "cannot say what it does" in said:
            res["unknown"].append(verb or said)
    if piped and res["network"]:
        res["unknown"].append(
            "the script it downloads from %s" % res["network"][0])

    res["text"] = _render(res)
    return res


def _render(r: dict) -> str:
    lines = ["I did not run it. Here is what it does, read from the command "
             "itself."]
    if r["callouts"]:
        lines.append("")
        lines.extend(r["callouts"])
    lines.append("")
    lines.append("Step by step:")
    for i, s in enumerate(r["steps"], 1):
        lines.append("%d. %s" % (i, s))
    if not r["steps"]:
        lines.append("1. I cannot break this into steps I understand.")
    if r["touches"]:
        lines.append("")
        lines.append("What it touches: " + "; ".join(
            "%s (%s)" % (p, w) for p, w in r["touches"]))
    if r["network"]:
        lines.append("What it reaches on the network: " +
                     ", ".join(r["network"]))
    if r["changes"]:
        lines.append("What it would change: " + "; ".join(r["changes"]))
    elif not r["unknown"]:
        lines.append("What it would change: nothing I can see.")
    if r["unknown"]:
        lines.append("")
        lines.append("What I cannot read: " + "; ".join(r["unknown"]) +
                     ". Anything past that point is not something I can tell "
                     "you from the command alone, so I am not going to call "
                     "it safe.")
    return "\n".join(lines)
