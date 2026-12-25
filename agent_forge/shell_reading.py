"""What a shell command line would run, read from its parse tree.

The patterns in the approval gate match text. This reads the line the way a
shell splits it, so the same action is seen through quoting, global options and
wrappers, and it says when the program or a deciding argument is only known once
the command runs.

It catches mistakes, not an attacker: a script, a build target or another
language passes it. The sandbox stays the boundary.

The text comes from the model and is read outside the sandbox, so its length is
capped, which also bounds the time to parse it, and any failure reads as "cannot
be told".
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from typing import Any

from agent_forge.observability import get_logger

logger = get_logger("shell_reading")

#: Longer input is not parsed. The parser takes about a second for the worst input
#: of this length, and its own time limit does not stop it reliably.
MAX_CHARS = 16 * 1024
#: How deep a command inside a command string is followed.
_MAX_DEPTH = 3
#: Most commands of one line that are looked at.
_MAX_COMMANDS = 2000

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh", "mksh", "rbash", "fish", "tcsh"})
_DELETERS = frozenset({"rm", "unlink", "shred", "truncate"})

#: Programs that run the command given to them: the options that take a value,
#: and the number of operands before the command.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    name: (frozenset(options.split()), operands)
    for name, options, operands in (
        ("sudo", "-u -g -C -p -h -U -r -t -D --user --group --chdir", 0),
        ("doas", "-u -C", 0),
        ("env", "-u -C --unset --chdir", 0),
        ("nice", "-n --adjustment", 0),
        ("ionice", "-c -n -p", 0),
        ("timeout", "-s -k --signal --kill-after", 1),
        ("stdbuf", "-i -o -e", 0),
        ("xargs", "-I -n -P -L -d -E -s -a --max-args --max-procs --delimiter --arg-file", 0),
        ("flock", "-w -E --timeout", 1),
        ("exec", "-a", 0),
        ("time", "-f -o", 0),
        ("nohup", "", 0),
        ("setsid", "", 0),
        ("command", "", 0),
        ("builtin", "", 0),
        ("busybox", "", 0),
        ("chronic", "", 0),
    )
}
#: Git options before the subcommand that take the next word.
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
#: Subcommands where an argument only known at run time can decide what is lost.
_GIT_DECIDING = frozenset({"push", "reset", "branch", "clean", "checkout", "restore", "switch"})


@dataclass(frozen=True)
class Reading:
    """What a command line would run."""

    #: Approval categories of the actions found, ``git_push`` included.
    kinds: frozenset[str] = frozenset()
    #: Why part of the line cannot be told before it runs, or ``""``.
    unreadable: str = ""


@dataclass(frozen=True)
class _Word:
    #: The word as the program gets it, or ``None`` when only the shell knows it.
    value: str | None
    #: The literal text it starts with.
    prefix: str = ""
    #: The program it names, when the part after the last ``/`` is literal.
    name: str | None = None
    #: It is a process substitution: its content is what a command prints.
    substitution: bool = False


@dataclass
class _Found:
    kinds: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)
    seen: int = 0

    def unreadable(self, reason: str) -> None:
        self.reasons.append(reason)


def _load_parser() -> Any:
    try:
        import tree_sitter_bash
        from tree_sitter import Language, Parser

        return Parser(Language(tree_sitter_bash.language()))
    except Exception as exc:  # noqa: BLE001 — without it the patterns still apply
        logger.warning("shell_parser_unavailable", error=str(exc))
        return None


_parser: Any = None
_loaded = False


def _parser_or_none() -> Any:
    global _parser, _loaded
    if not _loaded:
        _parser, _loaded = _load_parser(), True
    return _parser


def read(command: str) -> Reading:
    """Read *command*. Never raises; without a parser it finds nothing."""
    parser = _parser_or_none()
    if parser is None:
        return Reading()
    found = _Found()
    try:
        _read_into(parser, command, found, 0)
    except Exception as exc:  # noqa: BLE001 — a failure is never read as safe
        logger.warning("shell_reading_failed", error=type(exc).__name__)
        found.unreadable("the command could not be read")
    return Reading(frozenset(found.kinds), found.reasons[0] if found.reasons else "")


def _read_into(parser: Any, command: str, found: _Found, depth: int) -> None:
    if depth > _MAX_DEPTH:
        found.unreadable("commands are nested too deeply")
        return
    if len(command) > MAX_CHARS:
        found.unreadable("the command is too long to read")
        return
    source = command.encode("utf-8", errors="replace")
    tree = parser.parse(source)
    if tree.root_node.has_error:
        found.unreadable("its syntax could not be read")
    # Each node, and whether its standard input comes from the line.
    stack = [(tree.root_node, False)]
    while stack:
        node, fed = stack.pop()
        stack.extend(_children(node, fed))
        if node.type != "command":
            continue
        found.seen += 1
        if found.seen > _MAX_COMMANDS:
            found.unreadable("the command is too long to read")
            return
        words = _words(node)
        if words:
            herestring = any(child.type == "herestring_redirect" for child in node.children)
            _run(parser, words, found, depth, fed=fed or herestring)


def _children(node: Any, fed: bool) -> list[tuple[Any, bool]]:
    """The children of *node*, saying which of them read input written on the line."""
    children = node.children
    if node.type == "pipeline":
        first = node.named_children[0] if node.named_children else None
        return [(child, fed or child != first) for child in children]
    if node.type == "redirected_statement":
        fed = fed or any(
            child.type in ("heredoc_redirect", "herestring_redirect")
            or (child.type == "file_redirect" and child.children[0].type == "<")
            for child in node.named_children
        )
    elif node.type not in ("command", "negated_command"):
        # A compound command passes its input on; a substitution gets its own.
        fed = fed and node.type not in ("command_substitution", "process_substitution")
    return [(child, fed) for child in children]


def _words(node: Any) -> list[_Word]:
    """The program and its arguments, without assignments and redirections."""
    words: list[_Word] = []
    name = node.child_by_field_name("name")
    if name is None:
        return words
    words.append(_word(name, command_name=True))
    words.extend(_word(child) for child in node.children_by_field_name("argument"))
    return words


def _word(node: Any, *, command_name: bool = False) -> _Word:
    if node.type == "command_name":
        node = node.children[0]
    value, prefix = _value(node)
    text = node.text.decode("utf-8", errors="replace")
    if value is not None and command_name and node.type == "word" and re.search(r"[*?\[{]", text):
        value = None  # a pattern the shell replaces with file names
    name = None
    if value is not None:
        name = value.rsplit("/", 1)[-1]
    else:
        tail = re.search(r"/([A-Za-z0-9_.+-]+)[\"']?$", text)
        name = tail.group(1) if tail else None
    return _Word(value, prefix, name, node.type == "process_substitution")


def _value(node: Any) -> tuple[str | None, str]:
    """The literal value of *node* (or ``None``) and the literal text it starts with."""
    kind = node.type
    text = node.text.decode("utf-8", errors="replace")
    if kind in ("word", "number", "string_content"):
        if node.child_count:
            return None, ""
        literal = re.sub(r"\\(.)", r"\1", text.replace("\\\n", ""))
        return literal, literal
    if kind == "raw_string":
        return text[1:-1], text[1:-1]
    if kind == "ansi_c_string":
        literal = codecs.decode(text[2:-1], "unicode_escape")
        return literal, literal
    if kind == "string":
        parts = node.named_children
        if all(part.type == "string_content" for part in parts):
            literal = text[1:-1]
            return literal, literal
        first = parts[0] if parts and parts[0].type == "string_content" else None
        return None, first.text.decode("utf-8", errors="replace") if first else ""
    if kind == "concatenation":
        literal = ""
        for part in node.children:
            value, prefix = _value(part)
            if value is None:
                return None, literal + prefix
            literal += value
        return literal, literal
    return None, ""


def _run(
    parser: Any, words: list[_Word], found: _Found, depth: int, *, fed: bool, more: bool = False
) -> None:
    """Note what one command does. *more* means it gets further unknown arguments."""
    program, args = words[0].name, words[1:]
    if program is None:
        found.unreadable("the program is only known when it runs")
        return
    if program in _WRAPPERS:
        _run_wrapped(parser, program, args, found, depth, fed=fed)
    elif program in _SHELLS:
        _run_shell(parser, args, found, depth, fed=fed)
    elif program in _DELETERS:
        found.kinds.add("file_deletion")
    elif program == "git":
        _run_git(args, found, more=more)
    elif program == "find":
        _run_find(parser, args, found, depth)
    else:
        _run_other(parser, program, args, found, depth)


def _run_other(parser: Any, program: str, args: list[_Word], found: _Found, depth: int) -> None:
    """Note what a program that runs a command held in its arguments does."""
    if program in ("eval", "watch"):
        _run_text(parser, args, found, depth)
    elif program == "trap":
        operands = [word for word in args if word.value not in ("-", "-p", "-l", "--")]
        if len(operands) > 1:
            _run_text(parser, operands[:1], found, depth)
    elif program == "su":
        _run_option_text(parser, args, "-c", found, depth)
    elif program in ("source", ".") and args and args[0].substitution:
        found.unreadable("it runs what another command prints")


def _run_wrapped(
    parser: Any,
    program: str,
    args: list[_Word],
    found: _Found,
    depth: int,
    *,
    fed: bool,
) -> None:
    valued, operands = _WRAPPERS[program]
    index = 0
    while index < len(args):
        value = args[index].value
        if program == "env" and args[index].prefix.startswith(("-S", "--split-string")):
            found.unreadable("the program is only known when it runs")
            return
        if value == "--":
            index += 1
            break
        if program == "command" and value in ("-v", "-V"):
            return
        if program == "flock" and value == "-c":
            _run_text(parser, args[index + 1 : index + 2], found, depth)
            return
        if args[index].prefix.startswith("-") and len(args[index].prefix) > 1:
            last = f"-{value[-1]}" if value and not value.startswith("--") else value
            clustered = last in valued and len(value or "") > 2
            index += 2 if value in valued or clustered else 1
            continue
        if program in ("env", "sudo") and re.match(r"[A-Za-z_]\w*=", args[index].prefix):
            index += 1
            continue
        break
    rest = args[index + operands :]
    if rest:
        # xargs adds arguments read from its input; it does not pass that input on.
        _run(
            parser,
            rest,
            found,
            depth,
            fed=fed and program != "xargs",
            more=program == "xargs",
        )


def _run_shell(parser: Any, args: list[_Word], found: _Found, depth: int, *, fed: bool) -> None:
    for index, word in enumerate(args):
        value = word.value
        if value and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", value):
            _run_text(parser, args[index + 1 : index + 2], found, depth)
            return
        if word.substitution:
            found.unreadable("it runs what another command prints")
            return
        if not word.prefix.startswith(("-", "+")):
            return  # a script: what it holds is not read
    if fed:
        found.unreadable("it runs commands read from its input")


def _run_text(parser: Any, words: list[_Word], found: _Found, depth: int) -> None:
    """Read a command held in a string."""
    values = [word.value for word in words]
    if not values:
        return
    if any(value is None for value in values):
        found.unreadable("the command it runs is only known when it runs")
        return
    _read_into(parser, " ".join(value for value in values if value), found, depth + 1)


def _run_option_text(
    parser: Any, args: list[_Word], option: str, found: _Found, depth: int
) -> None:
    for index, word in enumerate(args):
        if word.value == option:
            _run_text(parser, args[index + 1 : index + 2], found, depth)
            return


def _run_find(parser: Any, args: list[_Word], found: _Found, depth: int) -> None:
    index = 0
    while index < len(args):
        value = args[index].value
        if value == "-delete":
            found.kinds.add("file_deletion")
        elif value in ("-exec", "-execdir", "-ok", "-okdir"):
            end = index + 1
            while end < len(args) and args[end].value not in (";", "+"):
                end += 1
            if end > index + 1:
                _run(parser, args[index + 1 : end], found, depth, fed=False)
            index = end
        index += 1


def _run_git(args: list[_Word], found: _Found, *, more: bool) -> None:
    index = 0
    while index < len(args) and args[index].prefix.startswith("-"):
        value = args[index].value
        if value == "-c" and index + 1 < len(args) and args[index + 1].prefix.startswith("alias."):
            found.unreadable("the git command is defined on the line")
        index += 2 if value in _GIT_VALUE_OPTIONS else 1
    if index >= len(args):
        return
    subcommand, rest = args[index].value, args[index + 1 :]
    if subcommand is None:
        found.unreadable("the git command is only known when it runs")
        return
    end = next((i for i, word in enumerate(rest) if word.value == "--"), len(rest))
    options = rest[:end]
    if subcommand in _GIT_DECIDING and (
        more
        or any(word.value is None and word.prefix[:1] in ("", "-", "+", ":") for word in options)
    ):
        found.unreadable("an argument that decides what git does is only known when it runs")
    kind = _git_kind(subcommand, [word.value or word.prefix for word in rest])
    if kind:
        found.kinds.add(kind)


def _git_kind(subcommand: str, args: list[str]) -> str:
    """The category of ``git <subcommand> <args>``, or ``""``."""
    options = args[: args.index("--")] if "--" in args else args
    short = "".join(a[1:] for a in options if a.startswith("-") and not a.startswith("--"))
    long = {a.split("=", 1)[0] for a in options if a.startswith("--")}
    forced = "f" in short or "--force" in long
    match subcommand:
        case "push":
            rewrites = (
                forced
                or "d" in short
                or long & {"--force-with-lease", "--delete", "--mirror", "--prune"}
                or any(a.startswith(("+", ":")) and len(a) > 1 for a in args)
            )
            return "git_force_push" if rewrites else "git_push"
        case "reset" if "--hard" in long:
            return "git_reset_hard"
        case "branch" if "D" in short or (forced and ("d" in short or "--delete" in long)):
            return "git_branch_delete"
        case "clean" if forced and "n" not in short and "--dry-run" not in long:
            return "git_clean"
        case "checkout" if forced or "--" in args or "." in args:
            return "git_discard_changes"
        case "switch" if forced or "--discard-changes" in long:
            return "git_discard_changes"
        case "restore" if not (("--staged" in long or "S" in short) and "--worktree" not in long):
            return "git_discard_changes"
        case "rm" if "--cached" not in long:
            return "file_deletion"
    return ""
