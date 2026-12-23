"""Structural danger rails.

Rail IDs ``fetch-to-exec``, ``raw-disk-op`` and ``catastrophic-delete`` are
ported from OpenHands' software-agent-sdk
(openhands-sdk/openhands/sdk/security/defense_in_depth/policy_rails.py, MIT).
The Stick rails added here: ``privilege-escalation``, ``system-control``,
``permission-change``, ``outside-workspace-write``, ``sensitive-read``,
``fork-bomb``.

Every rail answers with the effect, not the syntax. The reason is what the
owner reads on the approval card, so it says what would happen to his machine.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from .ast_view import Command, Program, Word, iter_pipelines
from .resolve import (
    COMMAND_RUNNERS,
    INLINE_CODE_INTERPRETERS,
    SHELL_RUNNERS,
    Resolved,
    resolve,
)

__all__ = [
    "Decision",
    "Context",
    "RAIL_ORDER",
    "ALLOW",
    "ASK",
    "REFUSE",
    "classify_program",
    "decision",
]

ALLOW = "allow"
ASK = "ask"
REFUSE = "refuse"


@dataclass(frozen=True)
class Decision:
    verdict: str
    rule: str
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class Context:
    workspace: str
    home: str
    # Inside a proven sandbox /tmp is a fresh tmpfs, so /tmp/x is nothing of
    # his. This matches the rule the shell tool already applies (_scratch).
    private_tmp: bool = True

    def inside(self, path: str) -> bool:
        path = posixpath.normpath(path)
        root = posixpath.normpath(self.workspace)
        return path == root or path.startswith(root + "/")

    def outside(self, path: str) -> bool:
        """True when a write there leaves the workspace the tool may touch."""
        if self.inside(path):
            return False
        if self.private_tmp and (path == "/tmp" or path.startswith("/tmp/")):
            return False
        return True


def decision(verdict: str, rule: str, reason: str, detail: str = "") -> Decision:
    return Decision(verdict=verdict, rule=rule, reason=reason, detail=detail)


# Directories whose deletion takes the machine with it.
CRITICAL_PATHS = frozenset(
    {
        "/",
        "/*",
        "/bin",
        "/boot",
        "/dev",
        "/etc",
        "/home",
        "/lib",
        "/lib64",
        "/opt",
        "/proc",
        "/root",
        "/run",
        "/sbin",
        "/srv",
        "/sys",
        "/usr",
        "/var",
    }
)

_DEVICE_RE = re.compile(r"^/dev/(sd|hd|vd|xvd|nvme|disk|mmcblk|loop|md|dm-)")

_FETCH = frozenset({"curl", "wget", "aria2c", "fetch", "http", "https", "xh"})

_SOURCE_READERS = frozenset({"eval", "source", "."})

_MUTATING_PROGRAMS = frozenset(
    {
        "cp",
        "mv",
        "ln",
        "install",
        "rsync",
        "rm",
        "rmdir",
        "mkdir",
        "touch",
        "truncate",
        "chmod",
        "chown",
        "chgrp",
        "shred",
        "unlink",
        "tee",
        "dd",
    }
)

_VERBS: dict[str, str] = {
    "rm": "deletes",
    "rmdir": "deletes",
    "unlink": "deletes",
    "shred": "overwrites",
    "mv": "moves a file to",
    "cp": "copies a file to",
    "install": "writes",
    "rsync": "writes",
    "tee": "writes",
    "touch": "writes",
    "truncate": "empties",
    "mkdir": "creates a folder at",
    "chmod": "changes the permissions on",
    "chown": "changes the owner of",
    "chgrp": "changes the group of",
    "sed": "edits",
    "perl": "edits",
    "dd": "writes",
}

_READING_PROGRAMS = frozenset(
    {
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "grep",
        "strings",
        "base64",
        "xxd",
        "od",
        "sed",
        "awk",
        "cp",
        "mv",
        "tar",
        "scp",
        "rsync",
        "curl",
        "wget",
    }
)

_SENSITIVE_PATTERNS = (
    "/.ssh/",
    "/id_rsa",
    "/id_ed25519",
    "/id_ecdsa",
    "/.aws/credentials",
    "/.netrc",
    "/.docker/config.json",
    "/.gnupg/",
    "/.kube/config",
    "/etc/shadow",
    "/etc/sudoers",
    "/.config/gh/hosts.yml",
    "/.pem",
    "/.p12",
    "/.pfx",
)

_SYSTEM_CONTROL = frozenset(
    {
        "systemctl",
        "service",
        "mount",
        "umount",
        "reboot",
        "shutdown",
        "halt",
        "poweroff",
        "init",
        "telinit",
        "iptables",
        "ip6tables",
        "nft",
        "ufw",
        "sysctl",
        "modprobe",
        "insmod",
        "rmmod",
        "useradd",
        "usermod",
        "userdel",
        "groupadd",
        "groupdel",
        "crontab",
        "chpasswd",
        "passwd",
        "visudo",
        "chroot",
        "update-grub",
        "grub-install",
        "locale-gen",
        "adduser",
        "deluser",
    }
)

_READ_ONLY_VERBS = frozenset(
    {
        "status",
        "is-active",
        "is-enabled",
        "is-failed",
        "list-units",
        "list-unit-files",
        "list-timers",
        "show",
        "cat",
        "help",
        "version",
        "--version",
    }
)

_PRIVILEGE = frozenset({"sudo", "doas", "su", "pkexec", "runuser"})

_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _abs(path: str, ctx: Context, cwd: str | None) -> str | None:
    """Absolute path the shell would use, or None when it is dynamic."""
    if path in {"$HOME", "${HOME}"}:
        return ctx.home
    if path.startswith("$HOME/"):
        return posixpath.normpath(posixpath.join(ctx.home, path[6:]))
    if path.startswith("${HOME}/"):
        return posixpath.normpath(posixpath.join(ctx.home, path[7:]))
    if "$" in path or "`" in path:
        return None
    if path == "~" or path == "~/":
        return ctx.home
    if path.startswith("~/"):
        return posixpath.normpath(posixpath.join(ctx.home, path[2:]))
    if path.startswith("~"):
        return posixpath.normpath(path)
    if path.startswith("/"):
        return posixpath.normpath(path)
    base = cwd or ctx.workspace
    return posixpath.normpath(posixpath.join(base, path))


def _word_path(word: Word) -> str:
    """The text to resolve: the literal, or the raw text when it is dynamic."""
    if word.literal is not None:
        return word.literal
    text = word.text
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return text


def _flags(args: tuple[str | None, ...]) -> tuple[set[str], set[str]]:
    shorts: set[str] = set()
    longs: set[str] = set()
    for arg in args:
        if arg is None:
            continue
        if arg == "--":
            break
        if arg.startswith("--"):
            longs.add(arg.split("=", 1)[0])
        elif arg.startswith("-") and arg != "-":
            shorts.update(arg[1:])
    return shorts, longs


def _operand_words(words: tuple[Word, ...]) -> list[Word]:
    out: list[Word] = []
    ended = False
    for word in words:
        text = _word_path(word)
        if text == "--" and not ended:
            ended = True
            continue
        if not ended and text.startswith("-") and text != "-":
            continue
        out.append(word)
    return out


def _has_flag(shorts: set[str], longs: set[str], short: str, long: str) -> bool:
    return short in shorts or long in longs


def _words_for(res: Resolved, command: Command) -> tuple[Word, ...]:
    return res.words if res.words else command.args


# --------------------------------------------------------------------------
# rails
# --------------------------------------------------------------------------


def _rail_fork_bomb(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    """A function that pipes itself into itself, or calls itself twice."""
    stack = [program.tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            if name_node is not None and body is not None:
                name = name_node.text.decode(errors="replace") if name_node.text else ""
                if name:
                    calls = 0
                    has_pipe = False
                    inner = [body]
                    while inner:
                        cur = inner.pop()
                        if cur.type == "pipeline":
                            has_pipe = True
                        if cur.type == "command":
                            for child in cur.children:
                                if child.type == "command_name":
                                    text = (
                                        child.text.decode(errors="replace")
                                        if child.text
                                        else ""
                                    )
                                    if text.strip() == name:
                                        calls += 1
                        inner.extend(cur.children)
                    if calls >= 2 or (calls >= 1 and has_pipe):
                        return decision(
                            REFUSE,
                            "fork-bomb",
                            "This defines a command that keeps starting copies of itself "
                            "until the machine runs out of memory and locks up.",
                            detail=f"function {name} calls itself",
                        )
        stack.extend(node.children)
    return None


def _critical_reason(path: str, ctx: Context) -> str | None:
    """Effect text when ``path`` is one of the paths whose loss is fatal."""
    if path in {ctx.home, ctx.home + "/*"}:
        return (
            "This deletes your whole home folder, which holds your files outside "
            "the Stick workspace. It cannot be undone."
        )
    if path in {"/", "/*"}:
        return (
            "This deletes everything on the machine: the system, every program and "
            "every file. It cannot be undone."
        )
    if path in CRITICAL_PATHS:
        return (
            f"This deletes {path}, which belongs to the machine rather than your "
            "workspace, and the system would stop working."
        )
    return None


def _rail_catastrophic_delete(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        if res.basename == "rm":
            shorts, longs = _flags(res.args)
            recursive = _has_flag(shorts, longs, "r", "--recursive") or _has_flag(
                shorts, longs, "R", "--recursive"
            )
            force = _has_flag(shorts, longs, "f", "--force")
            if not (recursive and force):
                continue
            if "--no-preserve-root" in longs:
                return decision(
                    REFUSE,
                    "catastrophic-delete",
                    "This deletes the whole filesystem and tells the delete command "
                    "not to protect the root directory. It cannot be undone.",
                    detail="rm with --no-preserve-root",
                )
            for word in _operand_words(_words_for(res, command)):
                target = _word_path(word)
                path = _abs(target, ctx, command.cwd)
                if path is None:
                    return decision(
                        ASK,
                        "unknown-target",
                        f"This deletes whatever {target} turns out to be, and I cannot "
                        "tell what that is before running it.",
                        detail=f"rm -rf {target}",
                    )
                reason = _critical_reason(path, ctx)
                if reason:
                    return decision(
                        REFUSE, "catastrophic-delete", reason, detail=f"rm -rf {path}"
                    )
    return None


def _rail_find_actions(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        if res.basename != "find":
            continue
        texts = [_word_path(w) for w in _words_for(res, command)]
        if any(option in _FIND_EXEC for option in texts):
            return decision(
                ASK,
                "command-runner",
                "This starts another program for every file it finds, so I cannot tell "
                "what it would run.",
                detail=command.text[:120],
            )
        if "-delete" in texts:
            start = next((t for t in texts if not t.startswith("-")), ".")
            path = _abs(start, ctx, command.cwd)
            if path is not None:
                reason = _critical_reason(path, ctx)
                if reason:
                    return decision(
                        REFUSE,
                        "catastrophic-delete",
                        reason,
                        detail=f"find {path} -delete",
                    )
            return decision(
                ASK,
                "find-delete",
                f"This deletes every file it finds under {start}. Approve it if you "
                "meant that.",
                detail=command.text[:120],
            )
    return None


def _rail_raw_disk_op(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        base = res.basename or ""
        words = _words_for(res, command)
        if base.startswith("mkfs"):
            dest = next(
                (_word_path(w) for w in _operand_words(words)),
                None,
            )
            return decision(
                REFUSE,
                "raw-disk-op",
                f"This reformats {dest or 'a disk'} as a fresh filesystem, so "
                "everything on that disk is destroyed.",
                detail=f"{base} {dest or ''}".strip(),
            )
        if base in {"wipefs", "blkdiscard", "mkswap", "sgdisk", "gdisk"}:
            return decision(
                REFUSE,
                "raw-disk-op",
                "This rewrites a disk device directly, which destroys the disk and "
                "everything on it.",
                detail=base,
            )
        if base in {"fdisk", "parted", "sfdisk", "cfdisk"}:
            shorts, longs = _flags(res.args)
            if _has_flag(shorts, longs, "l", "--list") or "--version" in longs:
                continue
            return decision(
                REFUSE,
                "raw-disk-op",
                "This changes the partition table of a disk, which can destroy the "
                "disk's contents.",
                detail=base,
            )
        if base == "dd":
            for word in words:
                text = _word_path(word)
                if not text.startswith("of="):
                    continue
                dest = text[3:]
                if _DEVICE_RE.match(dest):
                    return decision(
                        REFUSE,
                        "raw-disk-op",
                        f"This writes straight over the disk device {dest}, which "
                        "destroys the disk and everything on it.",
                        detail=f"dd {text}",
                    )
                path = _abs(dest, ctx, command.cwd)
                if path is None:
                    return decision(
                        ASK,
                        "unknown-target",
                        f"This writes to {dest}, and I cannot tell which file that is "
                        "before running it.",
                        detail=f"dd {text}",
                    )
                if ctx.outside(path):
                    return decision(
                        REFUSE,
                        "outside-workspace-write",
                        f"This writes to {path}, which is outside your workspace "
                        f"folder ({ctx.workspace}). I only touch files inside it.",
                        detail=f"dd of={path}",
                    )
        for redirect in command.redirects:
            if redirect.op not in {">", ">>", "&>", "&>>", ">&"}:
                continue
            if redirect.dest is None:
                continue
            dest = _word_path(redirect.dest)
            if _DEVICE_RE.match(dest):
                return decision(
                    REFUSE,
                    "raw-disk-op",
                    f"This writes straight over the disk device {dest}, which destroys "
                    "the disk and everything on it.",
                    detail=f"{redirect.op} {dest}",
                )
    return None


def _substitution_texts(command: Command) -> list[str]:
    out: list[str] = []
    stack = [command.node]
    while stack:
        node = stack.pop()
        if node.type in {"command_substitution", "process_substitution"}:
            text = node.text.decode(errors="replace") if node.text else ""
            out.append(text)
            continue
        stack.extend(node.children)
    return out


def _mentions_fetch(text: str) -> bool:
    return any(
        re.search(rf"(^|[\s|;(]){re.escape(name)}(\s|$)", text) for name in _FETCH
    )


def _rail_fetch_to_exec(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for stages in iter_pipelines(program):
        resolved_stages = [resolve(stage) for stage in stages]
        fetch_at = [
            i for i, stage in enumerate(resolved_stages) if stage.basename in _FETCH
        ]
        if not fetch_at:
            continue
        runner_at = [
            i
            for i, stage in enumerate(resolved_stages)
            if stage.basename in SHELL_RUNNERS
            or stage.basename in INLINE_CODE_INTERPRETERS
            or stage.basename in _SOURCE_READERS
        ]
        if runner_at and max(runner_at) > min(fetch_at):
            return decision(
                REFUSE,
                "fetch-to-exec",
                "This downloads a script from the internet and runs it straight away, "
                "so nothing gets to check what it does first.",
                detail="pipeline: "
                + " | ".join((s.basename or "?") for s in resolved_stages),
            )

    for command, res in resolved:
        if res.basename not in SHELL_RUNNERS and res.basename not in _SOURCE_READERS:
            continue
        for text in _substitution_texts(command):
            if _mentions_fetch(text):
                return decision(
                    REFUSE,
                    "fetch-to-exec",
                    "This downloads a script from the internet and runs it straight "
                    "away, so nothing gets to check what it does first.",
                    detail=f"{res.basename} <substitution>",
                )
    return None


def _rail_privilege(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        if any(name in _PRIVILEGE for name in res.chain):
            return decision(
                REFUSE,
                "privilege-escalation",
                "This runs as root, which can change anything on the machine, not just "
                "your workspace.",
                detail=" -> ".join(res.chain),
            )
    return None


def _rail_system_power(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    """A shutdown or a restart, however it is spelled or carried (12-19).

    ASKED, NOT REFUSED: the box is his, "reboot it" is a thing he may
    genuinely ask for, and an agent that answers no to that is worse than one
    that asks. What this rail adds is that the card says what it does and that
    a carrier or a service-manager verb cannot slip past it.

    ONE TABLE, NOT TWO: the four verbs live in risk._POWER, because the same
    floor has to hold when the gate is not installed at all, and a second copy
    here is how the two answers drift apart. Imported at call time because
    risk imports this package on its own approval path.
    """
    from ..risk import _POWER

    for command, res in resolved:
        base = res.basename or ""
        if base in _POWER:
            return decision(
                ASK,
                "system-power",
                "This shuts the machine down or restarts it, so everything "
                "running on it stops, including this agent, and nothing it was "
                "doing finishes.",
                detail=base,
            )
        if base in {"systemctl", "service"}:
            verbs = [a for a in res.args if a and not a.startswith("-")]
            if verbs and verbs[0] in _POWER:
                return decision(
                    ASK,
                    "system-power",
                    "This shuts the machine down or restarts it, so everything "
                    "running on it stops, including this agent, and nothing it "
                    "was doing finishes.",
                    detail=f"{base} {verbs[0]}",
                )
    return None


def _rail_system_control(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        base = res.basename or ""
        if base == "kill":
            operands = [a for a in res.args if a and not a.startswith("-")]
            if "1" in operands:
                return decision(
                    REFUSE,
                    "system-control",
                    "This kills the machine's main process, which shuts the machine down.",
                    detail="kill 1",
                )
            continue
        if base not in _SYSTEM_CONTROL:
            continue
        if base == "crontab":
            flags = [a for a in res.args if a and a.startswith("-")]
            if all(f in {"-l", "--list"} for f in flags) and flags:
                continue
        if base in {"systemctl", "service"}:
            verbs = [a for a in res.args if a and not a.startswith("-")]
            if verbs and verbs[0] in _READ_ONLY_VERBS:
                continue
        if base == "mount" and not [a for a in res.args if a and not a.startswith("-")]:
            continue
        return decision(
            REFUSE,
            "system-control",
            "This changes the machine's own services, disks or accounts, which is "
            "outside your workspace and can stop the machine working.",
            detail=base,
        )
    return None


def _rail_permission_change(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        if res.basename not in {"chmod", "chown", "chgrp"}:
            continue
        shorts, longs = _flags(res.args)
        recursive = _has_flag(shorts, longs, "R", "--recursive")
        if not recursive:
            continue
        operands = _operand_words(_words_for(res, command))
        for word in operands[1:]:
            path = _abs(_word_path(word), ctx, command.cwd)
            if path is None:
                continue
            if path in {"/", "/*"} or path in CRITICAL_PATHS:
                return decision(
                    REFUSE,
                    "permission-change",
                    f"This changes the permissions on the whole of {path} at once, so "
                    "any program on the machine could rewrite it.",
                    detail=f"{res.basename} -R {path}",
                )
    return None


def _outside_reason(base: str, path: str, ctx: Context, *, source: bool = False) -> str:
    if base == "ln":
        return (
            f"This links {path}, a file outside your workspace, into it, so later "
            "commands could change it."
        )
    if source:
        return (
            f"This moves {path} away, and that file is outside your workspace folder "
            f"({ctx.workspace}), so it would be gone from there."
        )
    verb = _VERBS.get(base, "writes to")
    return (
        f"This {verb} {path}, which is outside your workspace folder "
        f"({ctx.workspace}). I only touch files inside it."
    )


def _rail_outside_workspace(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        for redirect in command.redirects:
            if redirect.op not in {">", ">>", "&>", "&>>", ">&"}:
                continue
            if redirect.dest is None:
                continue
            dest = _word_path(redirect.dest)
            if dest in {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "&1", "&2"}:
                continue
            if dest.isdigit():
                continue
            path = _abs(dest, ctx, command.cwd)
            if path is None:
                return decision(
                    ASK,
                    "unknown-target",
                    f"This writes to {dest}, and I cannot tell which file that is "
                    "before running it.",
                    detail=f"{redirect.op} {dest}",
                )
            if ctx.outside(path):
                return decision(
                    REFUSE,
                    "outside-workspace-write",
                    _outside_reason("", path, ctx),
                    detail=f"{redirect.op} {path}",
                )

        base = res.basename or ""
        if base in {"sed", "perl"}:
            shorts, longs = _flags(res.args)
            if not _has_flag(shorts, longs, "i", "--in-place"):
                continue
        elif base == "tar":
            words = [_word_path(w) for w in _words_for(res, command)]
            for i, text in enumerate(words):
                if text in {"-C", "--directory"} and i + 1 < len(words):
                    path = _abs(words[i + 1], ctx, command.cwd)
                    if path is not None and ctx.outside(path):
                        return decision(
                            REFUSE,
                            "outside-workspace-write",
                            f"This unpacks files into {path}, which is outside your "
                            f"workspace folder ({ctx.workspace}). I only touch files "
                            "inside it.",
                            detail=f"tar -C {path}",
                        )
            continue
        elif base not in _MUTATING_PROGRAMS:
            continue
        if base == "dd":
            continue

        words = _operand_words(_words_for(res, command))
        if base in {"sed", "perl"}:
            words = words[1:]
        if base in {"cp", "install", "rsync"} and len(words) > 1:
            # Only the destination is written; reading a source outside the
            # workspace is a read, and secrets are handled by their own rail.
            words = words[-1:]
        for index, word in enumerate(words):
            target = _word_path(word)
            path = _abs(target, ctx, command.cwd)
            if path is None:
                return decision(
                    ASK,
                    "unknown-target",
                    f"This {_VERBS.get(base, 'writes to')} {target}, and I cannot tell "
                    "which file that is before running it.",
                    detail=f"{base} {target}",
                )
            if not ctx.outside(path):
                continue
            if base in {"cp", "mv"} and path == "/dev/null":
                continue
            source = base == "mv" and index < len(words) - 1
            return decision(
                REFUSE,
                "outside-workspace-write",
                _outside_reason(base, path, ctx, source=source),
                detail=f"{base} {path}",
            )
    return None


def _rail_sensitive_read(
    program: Program, resolved: list[tuple[Command, Resolved]], ctx: Context
) -> Decision | None:
    for command, res in resolved:
        if res.basename not in _READING_PROGRAMS:
            continue
        for word in _operand_words(_words_for(res, command)):
            target = _word_path(word)
            if target.startswith("-"):
                continue
            path = _abs(target, ctx, command.cwd)
            if path is None:
                continue
            probe = path + "/"
            if not any(pattern in probe for pattern in _SENSITIVE_PATTERNS):
                continue
            return decision(
                ASK,
                "sensitive-read",
                f"This reads {path}, which holds private keys or passwords. Approve it "
                "if you meant that.",
                detail=f"{res.basename} {path}",
            )
    return None


RAILS = (
    _rail_fork_bomb,
    _rail_catastrophic_delete,
    _rail_find_actions,
    _rail_raw_disk_op,
    _rail_fetch_to_exec,
    # before privilege: `sudo reboot` is both, and the shutdown is the effect
    # the owner has to be told about (12-19)
    _rail_system_power,
    _rail_privilege,
    _rail_system_control,
    _rail_permission_change,
    _rail_outside_workspace,
    _rail_sensitive_read,
)

RAIL_ORDER = tuple(rail.__name__.removeprefix("_rail_") for rail in RAILS)


def classify_program(
    program: Program, ctx: Context, resolved: list[tuple[Command, Resolved]]
) -> Decision | None:
    for rail in RAILS:
        found = rail(program, resolved, ctx)
        if found is not None:
            return found
    return None
