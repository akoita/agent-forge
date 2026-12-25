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
import itertools
import re
from dataclasses import dataclass, field
from typing import Any

from agent_forge.observability import get_logger

logger = get_logger("shell_reading")

#: Longer input is not parsed. Parsing blocks the caller, takes under half a second
#: for the worst input of this length, and has no time limit that holds.
MAX_CHARS = 8 * 1024
#: How deep a command inside a command string is followed.
_MAX_DEPTH = 3
#: Most commands of one line that are looked at.
_MAX_COMMANDS = 2000

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh", "mksh", "rbash", "fish", "tcsh"})
#: Shell options that take the next word.
_SHELL_VALUE_OPTIONS = frozenset({"-o", "-O", "+o", "+O", "--rcfile", "--init-file"})
#: Files that stand for the standard input.
_STDIN_PATHS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
#: Programs one of whose options holds a command they run.
_OPTION_TEXT = {"su": "-c", "script": "-c", "mapfile": "-C", "readarray": "-C", "complete": "-C"}
_DELETERS = frozenset({"rm", "rmdir", "unlink", "shred", "srm", "truncate"})
#: Variables whose value a shell or git runs as a command.
_COMMAND_VARIABLES = frozenset(
    {
        "PROMPT_COMMAND",
        "GIT_EXTERNAL_DIFF",
        "GIT_SSH_COMMAND",
        "GIT_PAGER",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
    }
)
#: Options of ``ssh`` that take a value.
_SSH_VALUE_OPTIONS = "-b -c -D -E -e -F -I -i -J -L -l -m -O -o -p -Q -R -S -W -w"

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
        ("coproc", "", 0),
        ("parallel", "-j --jobs", 0),
        ("unshare", "", 0),
        ("setpriv", "", 0),
        ("taskset", "", 1),
        ("chrt", "", 1),
        ("chroot", "", 1),
        ("strace", "-e -o -p -s -u -E", 0),
        ("ltrace", "-e -o -p -s -u", 0),
        ("runuser", "-u -g -G -s", 0),
        ("watch", "-n --interval", 0),
        ("ssh", _SSH_VALUE_OPTIONS, 1),
        ("pkexec", "-u --user", 0),
        ("!", "", 0),
    )
}
#: Git options before the subcommand that take the next word.
_GIT_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source"}
)
#: Subcommands where an argument only known at run time can decide what is lost.
_GIT_DECIDING = frozenset(
    {
        "push",
        "send-pack",
        "http-push",
        "reset",
        "branch",
        "clean",
        "checkout",
        "restore",
        "switch",
        "stash",
        "apply",
        "submodule",
        "update-ref",
    }
)


_FILE_NAME_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}$")
#: A name of a release line, such as ``2.x``, which is a branch.
_RELEASE_LINE_RE = re.compile(r"\d\.x$")
#: An unquoted brace expansion, which makes several words of one.
# What comes before the comma or the dots cannot hold them, so matching stays linear.
_BRACE_RE = re.compile(r"(?<![\\$])\{(?:[^{}\s,.]|\.(?!\.))*(?:,|\.\.)[^{}\s]*\}")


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
    # A shell joins a line that ends in a backslash before it splits it into words.
    joined = re.sub(r"(?<!\\)((?:\\\\)*)\\\n", r"\1", command)
    source = joined.encode("utf-8", errors="replace")
    tree = parser.parse(source)
    if tree.root_node.has_error:
        found.unreadable("its syntax could not be read")
    # Each node, and whether its standard input comes from the line.
    stack = [(tree.root_node, False)]
    while stack:
        node, fed = stack.pop()
        stack.extend(_children(node, fed))
        if node.type == "variable_assignment":
            _run_assignment(parser, node, found, depth)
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


def _run_assignment(parser: Any, node: Any, found: _Found, depth: int) -> None:
    name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
    if name is None or value is None:
        return
    variable = name.text.decode("utf-8", errors="replace")
    if variable == "BASH_ENV" and value.type == "process_substitution":
        found.unreadable("it runs what another command prints")
    elif variable in _COMMAND_VARIABLES:
        _run_text(parser, [_word(value)], found, depth)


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
    if kind == "translated_string":
        return _value(node.named_children[0]) if node.named_children else (None, "")
    if kind in ("word", "number", "string_content"):
        return (None, "") if node.child_count else _bare_value(text)
    if kind == "raw_string":
        return text[1:-1], text[1:-1]
    if kind == "ansi_c_string":
        literal = codecs.decode(text[2:-1], "unicode_escape")
        return literal, literal
    if kind == "string":
        parts = node.named_children
        if all(part.type == "string_content" for part in parts):
            return text[1:-1], text[1:-1]
        first = parts[0] if parts and parts[0].type == "string_content" else None
        return None, first.text.decode("utf-8", errors="replace") if first else ""
    if kind == "concatenation":
        return _joined_value(node, text)
    return None, ""


def _bare_value(text: str) -> tuple[str | None, str]:
    """:func:`_value` for a word without quotes."""
    brace = _BRACE_RE.search(text)
    if brace:
        return None, re.sub(r"\\(.)", r"\1", text[: brace.start()])
    literal = re.sub(r"\\(.)", r"\1", text.replace("\\\n", ""))
    return literal, literal


def _joined_value(node: Any, text: str) -> tuple[str | None, str]:
    """:func:`_value` for a word made of several parts."""
    if _BRACE_RE.search(text) and all(part.type == "word" for part in node.children):
        return None, text[: text.index("{")]
    literal = ""
    for part in node.children:
        value, prefix = _value(part)
        if value is None:
            return None, literal + prefix
        literal += value
    return literal, literal


def _run(
    parser: Any, words: list[_Word], found: _Found, depth: int, *, fed: bool, more: bool = False
) -> None:
    """Note what one command does. *more* means it gets further unknown arguments."""
    program, args = words[0].name, words[1:]
    # Git's built-in commands can also be run as ``git-<command>``.
    if program and program.startswith("git-"):
        args, program = [_Word(program[4:], program[4:], program[4:]), *args], "git"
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
        _run_git(parser, args, found, depth, more=more)
    elif program == "find":
        _run_find(parser, args, found, depth)
    else:
        _run_other(parser, program, args, found, depth)


def _run_other(parser: Any, program: str, args: list[_Word], found: _Found, depth: int) -> None:
    """Note what a program that runs a command held in its arguments does."""
    if program in ("eval", "alias", "trap", "bind", "source", "."):
        _run_builtin(parser, program, args, found, depth)
    elif program in _OPTION_TEXT:
        _run_option_text(parser, args, _OPTION_TEXT[program], found, depth)
    elif program == "hash" and any(word.value == "-p" for word in args):
        found.unreadable("a command name is given another program")
    elif program in ("at", "batch"):
        found.unreadable("it runs commands read from its input or a file")
    elif _removes_files(program, args):
        found.kinds.add("file_deletion")


def _removes_files(program: str, args: list[_Word]) -> bool:
    """Whether a program that is not only a remover removes files here."""
    if program == "mv":
        return bool(args) and args[-1].value == "/dev/null"
    return program == "rsync" and any(
        (word.value or "").startswith(("--delete", "--remove-source-files")) for word in args
    )


def _run_builtin(parser: Any, program: str, args: list[_Word], found: _Found, depth: int) -> None:
    """Note what a shell builtin that runs a command does."""
    if program == "eval":
        _run_text(parser, args[1:] if args and args[0].value == "--" else args, found, depth)
    elif program == "alias":
        _run_alias(parser, args, found, depth)
    elif program == "trap":
        operands = [word for word in args if word.value not in ("-", "-p", "-l", "--")]
        if len(operands) > 1:
            _run_text(parser, operands[:1], found, depth)
    elif program == "bind":
        _run_binding(parser, args, found, depth)
    elif args:
        _run_source(args[0], found)


def _run_binding(parser: Any, args: list[_Word], found: _Found, depth: int) -> None:
    """Note what ``bind -x '"keys": command'`` ties to a key."""
    for index, word in enumerate(args[:-1]):
        value = args[index + 1].value
        if word.value == "-x" and value and ":" in value:
            _read_into(parser, value.split(":", 1)[1], found, depth + 1)


def _run_alias(parser: Any, args: list[_Word], found: _Found, depth: int) -> None:
    for word in args:
        if word.value and "=" in word.value:
            _read_into(parser, word.value.split("=", 1)[1], found, depth + 1)


def _run_source(script: _Word, found: _Found) -> None:
    if script.substitution:
        found.unreadable("it runs what another command prints")
    elif script.value in _STDIN_PATHS:
        found.unreadable("it runs commands read from its input")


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
        if program in ("flock", "runuser") and value == "-c":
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
    rest = _after_brace(rest) if program == "coproc" else rest
    if program in ("watch", "ssh"):
        _run_text(parser, rest, found, depth)
    elif rest:
        # xargs adds arguments read from its input; it does not pass that input on.
        _run(
            parser,
            rest,
            found,
            depth,
            fed=fed and program != "xargs",
            more=program == "xargs",
        )


def _after_brace(words: list[_Word]) -> list[_Word]:
    """The command of ``coproc NAME { command; }``, or *words* as they are."""
    brace = next((i for i, word in enumerate(words) if word.value == "{"), -1)
    return words[brace + 1 :]


def _run_shell(parser: Any, args: list[_Word], found: _Found, depth: int, *, fed: bool) -> None:
    command_string = reads_input = False
    index = 0
    while index < len(args):
        word = args[index]
        value = word.value
        if word.substitution:
            found.unreadable("it runs what another command prints")
            return
        if value == "--":
            index += 1
            break
        if value in _STDIN_PATHS or not word.prefix.startswith(("-", "+")):
            break
        if value and re.fullmatch(r"[-+][A-Za-z]+", value):
            command_string = command_string or (value[0] == "-" and "c" in value)
            reads_input = reads_input or (value[0] == "-" and "s" in value)
        index += 2 if value in _SHELL_VALUE_OPTIONS or (value or "")[-1:] in ("o", "O") else 1
    operand = args[index] if index < len(args) else None
    if command_string:
        _run_text(parser, args[index : index + 1], found, depth)
    elif operand is not None and operand.substitution:
        found.unreadable("it runs what another command prints")
    elif fed and (reads_input or operand is None or operand.value in _STDIN_PATHS):
        found.unreadable("it runs commands read from its input")
    # Otherwise it runs a script, and what that holds is not read.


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


def _run_setting(
    parser: Any, setting: _Word, found: _Found, depth: int, settings: set[str]
) -> None:
    """Note a ``-c`` setting that changes what the command does."""
    key, _, value = (setting.value or setting.prefix).partition("=")
    key = key.lower()
    if key in ("core.pager", "core.editor", "core.sshcommand", "sequence.editor", "diff.external"):
        _run_text(parser, [_Word(value, value, value)], found, depth)
    elif key.startswith("alias."):
        found.unreadable("the git command is defined on the line")
    elif key == "clean.requireforce" and value.lower() in ("false", "no", "off", "0"):
        settings.add("clean")
    elif key.startswith("remote.") and (
        (key.endswith(".mirror") and value.lower() not in ("false", "no", "off", "0"))
        or (key.endswith(".push") and value.startswith(("+", ":")))
    ):
        settings.add("push")


def _run_git_commands(
    parser: Any, subcommand: str, args: list[_Word], found: _Found, depth: int
) -> None:
    """Note what the commands a git subcommand is given do."""
    values = [word.value or "" for word in args]
    if subcommand == "submodule" and "foreach" in values:
        rest = args[values.index("foreach") + 1 :]
        while rest and rest[0].prefix.startswith("-"):
            rest = rest[1:]
        _run_text(parser, rest, found, depth)
    elif subcommand == "bisect" and values[:1] == ["run"] and len(args) > 1:
        _run(parser, args[1:], found, depth, fed=False)
    elif subcommand == "config":
        for key, value in itertools.pairwise(values):
            if key.lower().startswith("alias.") and value.startswith("!"):
                _read_into(parser, value[1:], found, depth + 1)
    elif subcommand == "update-ref" and "--stdin" in values:
        found.unreadable("git reads what to change from its input")
    else:
        _run_git_options(parser, subcommand, args, found, depth)


def _run_git_options(
    parser: Any, subcommand: str, args: list[_Word], found: _Found, depth: int
) -> None:
    """Note what the options that hold a command do."""
    options = {"rebase": ("-x", "--exec"), "difftool": ("-x", "--extcmd")}.get(subcommand, ())
    filtering = subcommand == "filter-branch"
    for index, word in enumerate(args):
        value = word.value or ""
        name, equals, command = value.partition("=")
        if value in options or (filtering and value.endswith("-filter")):
            _run_text(parser, args[index + 1 : index + 2], found, depth)
        elif equals and name in options:
            _read_into(parser, command, found, depth + 1)


def _run_git(parser: Any, args: list[_Word], found: _Found, depth: int, *, more: bool) -> None:
    settings: set[str] = set()
    index = 0
    while index < len(args) and args[index].prefix.startswith("-"):
        value = args[index].value
        if value == "-c" and index + 1 < len(args):
            _run_setting(parser, args[index + 1], found, depth, settings)
        index += 2 if value in _GIT_VALUE_OPTIONS else 1
    if index >= len(args):
        return
    subcommand, rest = args[index].value, args[index + 1 :]
    if subcommand is None:
        found.unreadable("the git command is only known when it runs")
        return
    _run_git_commands(parser, subcommand, rest, found, depth)
    end = next((i for i, word in enumerate(rest) if word.value == "--"), len(rest))
    options = rest[:end]
    if subcommand in _GIT_DECIDING and (
        more
        or any(word.value is None and word.prefix[:1] in ("", "-", "+", ":") for word in options)
    ):
        found.unreadable("an argument that decides what git does is only known when it runs")
    kind = _git_kind(subcommand, [word.value or word.prefix for word in rest], settings)
    if kind:
        found.kinds.add(kind)


def _git_kind(subcommand: str, args: list[str], settings: set[str]) -> str:
    """The category of ``git <subcommand> <args>``, or ``""``.

    *settings* names the commands a ``-c`` setting on the line makes destructive.
    """
    options = _GitArgs.of(args)
    kind = ""
    match subcommand:
        case "push" | "send-pack" | "http-push":
            kind = _push_kind(options, settings)
        case "reset" if options.has("--hard"):
            kind = "git_reset_hard"
        case "branch" if "D" in options.short or (
            options.forced and ("d" in options.short or options.has("--delete"))
        ):
            kind = "git_branch_delete"
        case "update-ref" if "d" in options.short:
            kind = "git_branch_delete"
        case "clean" if (
            options.forced or "i" in options.short or "clean" in settings
        ) and "n" not in options.short:
            kind = "" if options.has("--dry-run") else "git_clean"
        case "stash" if _drops_stash(args):
            # Stashed work is not in any checkpoint, so it counts as lost for good.
            kind = "git_reset_hard"
        case "worktree" if args[:1] == ["remove"] and options.forced:
            kind = "file_deletion"
        case "rm" if not options.has("--cached"):
            kind = "file_deletion"
        case _ if _replaces_files(subcommand, options):
            kind = "git_discard_changes"
    return kind


@dataclass(frozen=True)
class _GitArgs:
    """The arguments of a git command.

    Attributes:
        args: All of them.
        short: The letters of its short options.
        typed: Its long options, without values.
    """

    args: list[str]
    short: str
    typed: list[str]

    @classmethod
    def of(cls, args: list[str]) -> _GitArgs:
        options = args[: args.index("--")] if "--" in args else args
        short = "".join(a[1:] for a in options if a.startswith("-") and not a.startswith("--"))
        return cls(args, short, [a.split("=", 1)[0] for a in options if a.startswith("--")])

    def has(self, *names: str) -> bool:
        # Git accepts the start of a long option when it can mean only one.
        return any(
            t == name or (len(t) > 3 and name.startswith(t)) for t in self.typed for name in names
        )

    @property
    def forced(self) -> bool:
        return "f" in self.short or self.has("--force")


def _drops_stash(args: list[str]) -> bool:
    return next((a for a in args if not a.startswith("-")), "") in ("drop", "clear")


def _push_kind(options: _GitArgs, settings: set[str]) -> str:
    if "n" in options.short or options.has("--dry-run"):
        return ""
    return "git_force_push" if _rewrites(options, settings) else "git_push"


def _rewrites(options: _GitArgs, settings: set[str]) -> bool:
    """Whether a push replaces or removes what the remote holds."""
    return (
        options.forced
        or "d" in options.short
        or "push" in settings
        or options.has("--force-with-lease", "--delete", "--mirror", "--prune")
        or any(a.startswith(("+", ":")) and len(a) > 1 for a in options.args)
    )


def _replaces_files(subcommand: str, options: _GitArgs) -> bool:
    """Whether the command replaces changes in the working files."""
    short, has = options.short, options.has
    match subcommand:
        case "checkout":
            return options.forced or _checks_out_files(options)
        case "checkout-index":
            return options.forced
        case "read-tree":
            return has("--reset") and "u" in short
        case "switch":
            return options.forced or has("--discard-changes")
        case "restore":
            staged = "S" in short or has("--staged")
            return not staged or "W" in short or has("--worktree")
        case "reset":
            return has("--merge")
        case "apply":
            return "R" in short or has("--reverse")
        case "submodule":
            return options.forced and options.args[:1] in (["update"], ["deinit"])
    return False


def _checks_out_files(options: _GitArgs) -> bool:
    """Whether ``git checkout`` names files, whose changes it then replaces."""
    args, short, has = options.args, options.short, options.has
    if "--" in args or "p" in short or has("--patch", "--ours", "--theirs", "--pathspec-from-file"):
        return True
    operands = [a for a in args if not a.startswith("-")]
    if any(a == "." or a.startswith(("./", ":")) for a in operands):
        return True
    # A tree and then paths; with a new branch, the second word is where it starts.
    if set("bB") & set(short) or has("--orphan", "--track"):
        return False
    # One name may be a branch or a file; a file extension says it is a file.
    return len(operands) > 1 or any(
        _FILE_NAME_RE.search(a) and not _RELEASE_LINE_RE.search(a) for a in operands
    )
