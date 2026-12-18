"""Typed views over a tree-sitter-bash parse.

Shape ported from OpenHands' software-agent-sdk
(openhands-sdk/openhands/sdk/security/_shell_ast.py, MIT, see PROVENANCE.md).
Trimmed to what the Solus policy layer needs: commands, their words, their
redirects, and the pipelines they sit in.

The one idea worth keeping from the original: a word is either literal or
"opaque". Opaque means the shell will substitute something we cannot see
(a variable, a command substitution, a glob). Everything downstream of that
distinction is what stops this from being a regex with extra steps.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

import tree_sitter_bash
from tree_sitter import Language, Node, Parser

__all__ = [
    "Command",
    "Program",
    "Redirect",
    "Word",
    "iter_commands",
    "iter_pipelines",
    "parse",
    "substitution_source",
]

_LANG = Language(tree_sitter_bash.language())

# Characters that mean the shell, not us, decides the word's value.
# Characters that mean the shell decides the word's value. `dynamic` words are
# ones whose value we cannot know at all (a variable, a substitution); `opaque`
# also covers globs, which the shell expands to file names.
_OPAQUE_CHARS = frozenset("`\\$*?[]{}()<>|&;!")
_DYNAMIC_CHARS = frozenset("`\\$")

_SUBSTITUTION_TYPES = frozenset(
    {
        "command_substitution",
        "process_substitution",
        "simple_expansion",
        "expansion",
        "arithmetic_expansion",
    }
)

_ARGUMENT_TYPES = frozenset(
    {
        "word",
        "string",
        "raw_string",
        "concatenation",
        "number",
        "simple_expansion",
        "expansion",
        "command_substitution",
        "process_substitution",
        "arithmetic_expansion",
    }
)

_REDIRECT_TYPES = frozenset(
    {"file_redirect", "heredoc_redirect", "herestring_redirect"}
)


@dataclass(frozen=True)
class Word:
    text: str
    node_type: str
    opaque: bool
    node: Node
    dynamic: bool = False

    @property
    def literal(self) -> str | None:
        """The word's value when the shell cannot change it, else None."""
        if self.opaque:
            return None
        text = self.text
        if self.node_type == "raw_string" and len(text) >= 2:
            return text[1:-1]
        if self.node_type == "string" and len(text) >= 2:
            return text[1:-1]
        return text


@dataclass(frozen=True)
class Redirect:
    op: str
    dest: Word | None
    heredoc: str | None = None
    node: Node | None = None


@dataclass(frozen=True)
class Command:
    name: Word | None
    args: tuple[Word, ...]
    redirects: tuple[Redirect, ...]
    node: Node
    cwd: str | None = None

    @property
    def text(self) -> str:
        return self.node.text.decode(errors="replace") if self.node.text else ""


@dataclass(frozen=True)
class Program:
    source: str
    tree: object
    has_error: bool


def parse(source: str) -> Program:
    """Parse ``source``. Raises UnicodeEncodeError on unencodable input."""
    tree = Parser(_LANG).parse(source.encode())
    return Program(source=source, tree=tree, has_error=tree.root_node.has_error)


def _word(node: Node) -> Word:
    text = node.text.decode(errors="replace") if node.text else ""
    if node.type in _SUBSTITUTION_TYPES:
        return Word(text=text, node_type=node.type, opaque=True, node=node, dynamic=True)
    if node.type == "raw_string":
        # Single quotes: the shell never expands anything inside.
        return Word(text=text, node_type=node.type, opaque=False, node=node)
    inner = text
    if node.type == "string" and len(text) >= 2:
        inner = text[1:-1]
    dynamic = any(ch in _DYNAMIC_CHARS for ch in inner)
    opaque = dynamic or any(ch in _OPAQUE_CHARS for ch in inner)
    return Word(
        text=text, node_type=node.type, opaque=opaque, node=node, dynamic=dynamic
    )


def _redirect(node: Node) -> Redirect:
    op = ""
    dest: Word | None = None
    heredoc: str | None = None
    for child in node.children:
        if child.type in {"<<", "<<<", ">", ">>", ">&", "<", "<&", "&>", "&>>"}:
            op = child.type
        elif child.type in _ARGUMENT_TYPES and dest is None:
            dest = _word(child)
        elif child.type == "heredoc_body":
            heredoc = child.text.decode(errors="replace") if child.text else ""
    if node.type == "heredoc_redirect":
        for child in node.children:
            if child.type == "heredoc_body":
                heredoc = child.text.decode(errors="replace") if child.text else ""
    return Redirect(op=op, dest=dest, heredoc=heredoc, node=node)


def _last_command_node(node: Node) -> Node | None:
    """The last simple command under ``node`` in source order."""
    best: Node | None = None
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type == "command":
            if best is None or cur.end_byte > best.end_byte:
                best = cur
            continue
        stack.extend(cur.children)
    return best


def _build_command(
    node: Node,
    cwd: str | None,
    pending: tuple[int, tuple[Redirect, ...]] | None = None,
) -> Command:
    name: Word | None = None
    args: list[Word] = []
    redirects: list[Redirect] = []

    # Redirects that wrap this command live on the parent statement, which may
    # wrap a whole list ("a && b > f" redirects b, not a).
    if pending is not None and pending[0] == id(node):
        redirects.extend(pending[1])

    for i, child in enumerate(node.children):
        field = node.field_name_for_child(i)
        if child.type == "command_name":
            for grand in child.children:
                if grand.type in _ARGUMENT_TYPES:
                    name = _word(grand)
                    break
            if name is None:
                name = _word(child)
        elif field == "name" and name is None:
            name = _word(child)
        elif child.type in _REDIRECT_TYPES:
            redirects.append(_redirect(child))
        elif child.type in _ARGUMENT_TYPES:
            args.append(_word(child))

    return Command(
        name=name,
        args=tuple(args),
        redirects=tuple(redirects),
        node=node,
        cwd=cwd,
    )


_SEQUENTIAL = frozenset(
    {"program", "list", "do_group", "compound_statement", "subshell", "block"}
)


def iter_commands(program: Program, cwd: str | None = None) -> Iterator[Command]:
    """Yield every simple command in source order, with its working directory.

    Descends into substitutions, subshells, loops and function bodies. Tracks
    ``cd`` across sequential lists so ``cd /etc && echo x > passwd`` is seen
    the way the shell will see it.
    """
    yield from _walk(program.tree.root_node, cwd)


def _walk(
    node: Node,
    cwd: str | None,
    pending: tuple[int, tuple[Redirect, ...]] | None = None,
) -> Iterator[Command]:
    if node.type == "redirected_statement":
        redirects = tuple(
            _redirect(child) for child in node.children if child.type in _REDIRECT_TYPES
        )
        last = _last_command_node(node)
        pending = (id(last), redirects) if last is not None else None
    if node.type == "command":
        command = _build_command(node, cwd, pending)
        yield command
        # Substitutions inside arguments may hold their own commands.
        for child in node.children:
            if child.type in _SUBSTITUTION_TYPES:
                yield from _walk(child, cwd)
        return

    sequential = node.type in _SEQUENTIAL
    current = cwd
    for child in node.children:
        if child.type in {"comment", "heredoc_body", "heredoc_start"}:
            continue
        for command in _walk(child, current, pending):
            yield command
            if sequential and _is_cd_to(command):
                target = command.args[0].literal if command.args else None
                if target is not None:
                    current = _normalise_cd(current, target)


def _is_cd_to(command: Command) -> bool:
    if command.name is None or command.name.literal is None:
        return False
    if command.name.literal != "cd":
        return False
    return bool(command.args) and command.args[0].literal is not None


def _normalise_cd(cwd: str | None, target: str) -> str:
    import posixpath

    if target == "~" or target.startswith("~/"):
        base = posixpath.expanduser(target)
        return posixpath.normpath(base)
    if target.startswith("/"):
        return posixpath.normpath(target)
    base = cwd or "."
    return posixpath.normpath(posixpath.join(base, target))


def iter_pipelines(program: Program) -> Iterator[list[Command]]:
    """Yield each pipeline as its stages, left to right."""

    def walk(node: Node) -> Iterator[list[Command]]:
        if node.type == "pipeline":
            stages: list[Command] = []
            for child in node.children:
                if child.type == "command":
                    stages.append(_build_command(child, None))
                elif child.type == "redirected_statement":
                    for grand in child.children:
                        if grand.type == "command":
                            stages.append(_build_command(grand, None))
            if len(stages) > 1:
                yield stages
        for child in node.children:
            yield from walk(child)

    yield from walk(program.tree.root_node)


def substitution_source(word: "Word | None") -> str | None:
    """The shell source inside a word that is exactly one command substitution.

    ``$(...)`` on its own, or a double-quoted string whose only content is one
    substitution. Text around it, two of them, or an arithmetic ``$((...))``
    is not one value this can resolve, and the caller is told so.
    """
    if word is None:
        return None
    found = []
    stack = [word.node]
    while stack:
        node = stack.pop()
        if node.type in {"command_substitution", "process_substitution"}:
            found.append(node)
            continue
        stack.extend(node.children)
    if len(found) != 1 or found[0].type != "command_substitution":
        return None
    node = found[0]
    text = node.text.decode(errors="replace") if node.text else ""
    if not text.startswith("$("):
        return None
    inner = text[2:-1]
    if inner.startswith("("):
        return None                    # arithmetic expansion
    whole = word.text.strip()
    if whole.startswith('"') and whole.endswith('"') and len(whole) >= 2:
        whole = whole[1:-1]
    if whole != text:
        return None                    # text around the substitution
    return inner
