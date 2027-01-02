"""Run git on the host against folders that a sandbox can write.

A sandboxed agent can write the workspace, and git on the host reads its
configuration from the workspace's git dir. Some settings run programs:
``core.fsmonitor`` runs on every ``git status``, and a submodule brings its
own configuration. The sandbox keeps ``.git/config`` and ``.git/hooks``
read-only and pins ``.git`` itself, but host git must not depend on that
alone. Every host git call against a workspace goes through this module:

* :data:`SAFE_GIT_CONFIG` turns off the settings that run programs during
  read-only commands, and never descends into submodules.
* :func:`check_git_dir` refuses a git dir the workspace could have redirected:
  a ``commondir`` file in a main repository, a ``.git`` file that points back
  inside the work tree, a linked worktree whose shared dir is not the
  repository that holds it, or a ``.git`` that changed after a sandbox started
  on the folder (see :func:`remember_git_dir`).

The user's own global and system git config stays in effect: it is outside
every sandbox.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from agent_forge import contained_files
from agent_forge.host_programs import (
    clean_path,
    program_path,
    sandbox_can_write,
    work_tree_top,
)

#: ``-c`` settings for every host git command. Command-line settings override
#: every config file, including one the workspace could have written.
SAFE_GIT_CONFIG: tuple[str, ...] = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
    "-c",
    "diff.ignoreSubmodules=all",
    "-c",
    "status.submoduleSummary=false",
    "-c",
    "protocol.ext.allow=never",
)
#: No hook of the repository runs for a host git command, unless the caller
#: says the user's own hooks are meant to run (``user_hooks``).
_NO_HOOKS: tuple[str, ...] = ("-c", f"core.hooksPath={os.devnull}")


def isolated_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a minimal environment for a harness-owned git command.

    Only ``PATH`` is inherited. The system and global git config are ignored,
    so the user's hooks, filters and credential helpers never run, and git
    never prompts. Use it for repositories the harness creates or manages,
    such as worktrees and verification checkouts.

    Args:
        extra: Variables to add on top, such as an author identity.
    """
    env = {
        "PATH": clean_path(),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    if extra:
        env.update(extra)
    return env


class UnsafeGitDirError(PermissionError):
    """The workspace's git dir may have been redirected from inside a sandbox."""


_Identity = tuple[int, int] | None

_lock = threading.Lock()
_remembered: dict[str, _Identity] = {}


@dataclass(frozen=True)
class _Seal:
    """What git would run from a ``.git`` folder, as it was before a sandbox started.

    A file that cannot be compared safely is ``None``: larger than the cap, or a
    link, pipe or folder in its place.
    """

    config: bytes | None
    worktree_config: bytes | None
    hooks: tuple[tuple[str, str], ...]


_sealed: dict[str, _Seal] = {}
_SEALED_FILE_CAP = 1_048_576
_UNREADABLE = "unreadable"
_NOT_COMPARABLE = "a git settings file that cannot be compared (over 1 MiB, or not a plain file)"
#: Settings host git itself changes, such as the upstream that a push records.
#: None of them names a program or a place to push to.
_HARMLESS_KEY = re.compile(r"^branch\..+\.(remote|merge|rebase)$")
#: The first part of each path a sandbox mounts read-only (see
#: ``PROTECTED_WORKSPACE_PATHS`` in :mod:`agent_forge.sandbox.base`).
_PROTECTED_NAMES = (".git", ".vscode", ".idea", ".agent-forge", ".agents")
_SPELLINGS_TRIED = 16


def _other_spelling(name: str) -> str:
    """Return *name* with the case of its letters swapped, ``""`` when it has none."""
    other = name.swapcase()
    return "" if other == name else other


def _probe_empty_folder(root: Path) -> bool:
    """Create one file in *root* and look for it under another spelling."""
    try:
        descriptor, made = tempfile.mkstemp(prefix=".agent-forge-probe-", suffix="-aA", dir=root)
    except OSError:
        return False
    os.close(descriptor)
    try:
        return os.path.lexists(root / _other_spelling(os.path.basename(made)))
    finally:
        with contextlib.suppress(OSError):
            os.unlink(made)


def disk_ignores_case(root: str | os.PathLike[str]) -> bool:
    """Return True when the disk under *root* opens a name under another spelling.

    There a read-only mount of ``.git/config`` does not hold: a sandbox reaches
    the same file as ``.GIT/config``. The test takes names the folder already
    has, the protected ones first, and looks for each under a spelling the
    folder does not list. So it does not depend on how one entry is spelled,
    which a command in a sandbox can change by renaming it. A folder with no
    usable name gets one short-lived probe file.
    """
    folder = Path(root)
    try:
        listed = set(os.listdir(folder))
    except OSError:
        return False
    known = [name for name in listed if name.casefold() in _PROTECTED_NAMES]
    others = sorted(listed.difference(known))
    tried = 0
    for name in (*sorted(known), *others):
        other = _other_spelling(name)
        if not other or other in listed:
            continue
        # Found by lstat although the folder lists no such name.
        if os.path.lexists(folder / other):
            return True
        tried += 1
        if tried >= _SPELLINGS_TRIED:
            return False
    return False if tried else _probe_empty_folder(folder)


def _read_sealed(root: Path, rel: str) -> bytes | None:
    """Return the file's bytes, ``b""`` when missing, ``None`` when not comparable.

    Git reads past any cap of ours, so a file longer than the cap is never
    treated as the part that was read.
    """
    try:
        return contained_files.read_file(root, rel, max_bytes=_SEALED_FILE_CAP)
    except FileNotFoundError:
        return b""
    except (ValueError, OSError):
        return None


def _is_plain_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _hook_mark(root: Path, name: str) -> str:
    rel = f".git/hooks/{name}"
    try:
        # A hook manager may link its hooks: compare where the link points.
        return f"link:{os.readlink(root / rel)}"
    except OSError:
        pass
    if (root / rel).is_dir():
        return "folder"
    data = _read_sealed(root, rel)
    return _UNREADABLE if data is None else hashlib.sha256(data).hexdigest()


def _seal(root: Path) -> _Seal:
    if _is_plain_file(root / ".git"):
        # A linked worktree: ``.git`` is a file that points at the git dir. Its
        # bytes are compared whole, since a pointer does not parse as settings.
        return _Seal(_read_sealed(root, ".git"), b"", ())
    try:
        names = sorted(os.listdir(root / ".git" / "hooks"))
    except OSError:
        names = []
    hooks = tuple((name.casefold(), _hook_mark(root, name)) for name in names)
    return _Seal(
        _read_sealed(root, ".git/config"),
        _read_sealed(root, ".git/config.worktree"),
        hooks,
    )


def git_file_settings(config: bytes) -> dict[str, tuple[str, ...]] | None:
    """Return each key of a git config file with its values, ``None`` when unreadable."""
    try:
        listed = subprocess.run(  # noqa: S603
            [program_path("git"), "config", "--file", "-", "--no-includes", "--list", "-z"],
            input=config,
            capture_output=True,
            check=False,
            env=isolated_git_env(),
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.returncode != 0:
        return None
    found: dict[str, list[str]] = {}
    for entry in listed.stdout.decode("utf-8", errors="replace").split("\0"):
        if entry:
            key, _, value = entry.partition("\n")
            found.setdefault(key, []).append(value)
    return {key: tuple(values) for key, values in found.items()}


def _changed_setting(before: bytes | None, after: bytes | None) -> str:
    """Return a setting that differs and may name a program, or ``""``."""
    if before is None or after is None:
        return _NOT_COMPARABLE
    if before == after:
        return ""
    old, new = git_file_settings(before), git_file_settings(after)
    if old is None or new is None:
        return "the file cannot be read"
    for key in sorted(set(old) | set(new)):
        if old.get(key) != new.get(key) and not _HARMLESS_KEY.match(key):
            return key
    return ""


def _check_seal(root: Path, seal: _Seal) -> None:
    now = _seal(root)
    what = ""
    if now.hooks != seal.hooks or any(mark == _UNREADABLE for _, mark in now.hooks):
        what = "a file in .git/hooks"
    else:
        changed = _changed_setting(seal.config, now.config) or _changed_setting(
            seal.worktree_config, now.worktree_config
        )
        what = f"the git setting {changed}" if changed else ""
        if changed == _NOT_COMPARABLE:
            what = changed
    if what:
        msg = (
            f"In {root}, {what} changed after an agent sandbox started there, and this "
            "disk does not let agent-forge keep those files read-only. agent-forge will "
            "not run git in the folder. Check .git/config and .git/hooks, then restart "
            "agent-forge to trust them again."
        )
        raise UnsafeGitDirError(msg)


def _identity(marker: Path) -> _Identity:
    try:
        st = os.lstat(marker)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def remember_git_dir(root: str | os.PathLike[str], *, replace: bool = False) -> None:
    """Record which ``.git`` *root* has before a sandbox may write it.

    Sandbox backends call this when they mount a folder. Later host git calls
    in that folder are refused if its ``.git`` was replaced, removed or
    created. Pass *replace* when agent-forge itself creates the repository on
    the host.
    """
    key = os.path.realpath(root)
    ident = _identity(Path(key) / ".git")
    with _lock:
        if replace or key not in _remembered:
            _remembered[key] = ident
            _sealed.pop(key, None)
            if disk_ignores_case(key):
                _sealed[key] = _seal(Path(key))


def forget_git_dirs() -> None:
    """Drop every remembered folder (tests)."""
    with _lock:
        _remembered.clear()
        _sealed.clear()


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _read_pointer(path: Path, prefix: str = "") -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if prefix:
        if not text.startswith(prefix):
            return None
        text = text.removeprefix(prefix).strip()
    return text or None


def _resolve_from(base: Path, raw: str) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = base / candidate
    return Path(os.path.realpath(candidate))


def _check_remembered(cwd: Path) -> None:
    with _lock:
        items = list(_remembered.items())
        seals = dict(_sealed)
    for key, ident in items:
        root = Path(key)
        if not _inside(cwd, root):
            continue
        if _identity(root / ".git") != ident:
            msg = (
                f"The .git entry in {root} changed after an agent sandbox started there, "
                "so agent-forge will not run git in it. Check the folder, then restart "
                "agent-forge to trust it again."
            )
            raise UnsafeGitDirError(msg)
        if key in seals:
            _check_seal(root, seals[key])


def _check_shared_dir(top: Path, raw_gitdir: str) -> None:
    """Refuse a linked worktree whose shared dir is not the repository holding it.

    Git reads config and hooks from the shared dir that ``commondir`` names. It
    always writes that file as ``../..``: a worktree's private dir is
    ``<shared dir>/worktrees/<name>``. Another sandbox may write the main
    repository's git dir, so a file or link there that leads elsewhere is refused.
    """
    # As written in .git, which sandboxes keep read-only; links are resolved below.
    private = Path(os.path.normpath(top / raw_gitdir))
    if not os.path.lexists(private / "commondir"):
        return
    shared = Path(os.path.realpath(private.parent.parent))
    named = _read_pointer(private / "commondir")
    if (
        private.parent.name == "worktrees"
        and Path(os.path.realpath(private)) == shared / "worktrees" / private.name
        and named is not None
        and _resolve_from(shared / "worktrees" / private.name, named) == shared
    ):
        # Git reads that repository's settings and hooks here too.
        _check_remembered(shared)
        return
    msg = f"The git dir of {top} takes its shared dir from outside its own repository."
    raise UnsafeGitDirError(msg)


def check_git_dir(cwd: str | os.PathLike[str]) -> None:
    """Refuse to run git in *cwd* when its git dir could point at sandbox-written config.

    Raises:
        UnsafeGitDirError: When the git dir was replaced, or is redirected
            into the work tree.
    """
    here = Path(os.path.realpath(cwd))
    _check_remembered(here)
    for top in (here, *here.parents):
        marker = top / ".git"
        if not os.path.lexists(marker):
            continue
        if marker.is_dir():
            # Only a linked worktree's private git dir has a commondir file; in
            # a main repository it would send git to another config.
            if os.path.lexists(marker / "commondir"):
                msg = f"{marker} has a commondir file, which a main repository never has."
                raise UnsafeGitDirError(msg)
            return
        raw = _read_pointer(marker, "gitdir:")
        if raw is None:
            return
        gitdir = _resolve_from(top, raw)
        if _inside(gitdir, top):
            msg = f"{marker} points git at {gitdir}, inside the work tree."
            raise UnsafeGitDirError(msg)
        _check_shared_dir(top, raw)
        return


#: Commands that show changes, and the options that keep them from running a
#: diff or conversion program named in the repository's configuration.
_SHOWS_CHANGES = frozenset({"diff", "show", "log"})
_NO_DIFF_PROGRAMS = ("--no-ext-diff", "--no-textconv")
#: Commands that compare the work tree with the index. For a folder recorded
#: as a link to another repository they would start git inside that folder,
#: which reads its settings. Only this command-line option always wins: a
#: setting can be overridden from a file in the work tree.
_COMPARES_WORK_TREE = frozenset({"status", "diff", "diff-files", "diff-index"})
_NO_LINKED_REPOSITORIES = "--ignore-submodules=all"
#: Commands that, unless quiet, end by listing local changes the same way.
_LISTS_CHANGES_AFTER = frozenset({"checkout", "switch"})
#: ``commit`` lists them as well when nothing is staged, unless that is allowed.
#: Callers look for staged files first, so this matters only when they are gone since.
_NO_LIST_WHEN_EMPTY = "--allow-empty"
#: Global git options that take a value as their next argument.
_TAKES_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
#: ``commit`` options that stage from the work tree, and those whose next argument is a value.
_COMMIT_STAGES = frozenset({"-a", "--all", "-i", "--include", "-o", "--only", "-p", "--patch"})
_COMMIT_VALUES = frozenset({"-m", "--message", "-F", "--file", "-C", "-c", "--author", "--date"})
_LINK_MODE = "160000"


class UnsafeGitCommandError(ValueError):
    """A host git command that this module cannot make safe; a programming error."""


def _command_index(args: list[str]) -> int:
    """Where the git command name is in *args*, after the global options."""
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in _TAKES_VALUE else 1
    return index


def _refuse_unsafe(command: str, rest: list[str]) -> None:
    """Refuse the forms that look into linked repositories and cannot be told not to."""
    if command == "describe" and any(arg.startswith(("--dirty", "--broken")) for arg in rest):
        msg = "git describe --dirty looks into linked repositories; compare with status instead"
        raise UnsafeGitCommandError(msg)
    if command == "rm" and not any(
        arg in ("-f", "--force") for arg in rest[: rest.index("--") if "--" in rest else None]
    ):
        # With --cached, --force leaves the files alone.
        msg = "git rm looks into linked repositories unless it is forced; pass --force"
        raise UnsafeGitCommandError(msg)
    if command != "commit":
        return
    skip = False
    for arg in rest:
        if skip:
            skip = False
        elif arg == "--":
            break
        elif arg in _COMMIT_VALUES:
            skip = True
        elif arg in _COMMIT_STAGES or (
            arg.startswith("-") and not arg.startswith("--") and "a" in arg[1:]
        ):
            msg = "git commit must not stage from the work tree here; stage with add first"
            raise UnsafeGitCommandError(msg)
    if "--" in rest:
        msg = "git commit with paths stages from the work tree; stage with add first"
        raise UnsafeGitCommandError(msg)


def git_argv(
    *args: str,
    user_hooks: bool = False,
    cwd: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
) -> list[str]:
    """``git`` with :data:`SAFE_GIT_CONFIG`, followed by *args*.

    A command that shows changes also gets ``--no-ext-diff --no-textconv``, and
    one that compares the work tree never looks into a linked repository.
    ``git commit`` gets ``--allow-empty``, so look for staged files before it.
    ``git add`` never stages a folder the index records as a link to another
    repository: each one is excluded by its exact path.

    Args:
        *args: The git command and its arguments.
        user_hooks: Let the repository's hooks run. Only for a command the user
            asked for on their own checkout.
        cwd: Where the command runs. ``git add`` needs it.
        env: The command's environment, when it names another index or git dir.

    Raises:
        UnsafeGitCommandError: For a form of a command that cannot be made safe.
        UnsafeGitDirError: The index could not be read, or a path to add is a link.
    """
    out = list(args)
    index = _command_index(out)
    if cwd is not None and index < len(out) and out[index] == "add":
        return _argv(_add_argv(cwd, out, env), user_hooks=user_hooks, checked_add=True)
    return _argv(out, user_hooks=user_hooks, checked_add=False)


def _argv(out: list[str], *, user_hooks: bool, checked_add: bool) -> list[str]:
    index = _command_index(out)
    if index < len(out):
        command = out[index]
        if command == "add" and not checked_add:
            msg = "git add needs safe_git_argv, which keeps linked repositories out"
            raise UnsafeGitCommandError(msg)
        _refuse_unsafe(command, out[index + 1 :])
        extra: list[str] = []
        if command in _COMPARES_WORK_TREE:
            extra.append(_NO_LINKED_REPOSITORIES)
        if command in _LISTS_CHANGES_AFTER:
            # Errors are still printed.
            extra.append("--quiet")
        if command == "commit":
            extra.append(_NO_LIST_WHEN_EMPTY)
        if command in _SHOWS_CHANGES:
            # Always, even if a caller passed them: a file may be named like an option.
            extra.extend(_NO_DIFF_PROGRAMS)
        out[index + 1 : index + 1] = extra
    hooks = () if user_hooks else _NO_HOOKS
    return [program_path("git"), *SAFE_GIT_CONFIG, *hooks, *out]


def linked_repositories(
    cwd: str | os.PathLike[str], *global_options: str, env: dict[str, str] | None = None
) -> list[str]:
    """Paths the index records as links to other repositories, from the top folder.

    Only the index is read: nothing in the work tree is opened.

    Args:
        cwd: A folder of the repository.
        *global_options: The options before the command, such as ``--git-dir``.
        env: The environment of the command, which can name another index.

    Raises:
        UnsafeGitDirError: The index could not be listed.
    """
    argv = _argv(
        [*global_options, "ls-files", "--stage", "--full-name", "-z"],
        user_hooks=False,
        checked_add=False,
    )
    try:
        listed = subprocess.run(  # noqa: S603
            argv, cwd=cwd, env=env, capture_output=True, check=False, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"Could not list the linked repositories of {cwd}: {exc}"
        raise UnsafeGitDirError(msg) from exc
    if listed.returncode != 0:
        if b"not a git repository" in listed.stderr:
            return []
        detail = listed.stderr.decode(errors="replace").strip()
        msg = f"Could not list the linked repositories of {cwd}: {detail}"
        raise UnsafeGitDirError(msg)
    found: list[str] = []
    for entry in listed.stdout.split(b"\0"):
        head, _, path = entry.partition(b"\t")
        if head.startswith(_LINK_MODE.encode() + b" ") and path:
            found.append(os.fsdecode(path))
    return sorted(set(found))


def _add_argv(cwd: str | os.PathLike[str], out: list[str], env: dict[str, str] | None) -> list[str]:
    """*out*, a ``git add``, with every linked repository kept out of it."""
    index = _command_index(out)
    links = linked_repositories(cwd, *out[:index], env=env)
    if not links:
        return out
    rest = out[index + 1 :]
    if (
        "--literal-pathspecs" in out[:index]
        or (env or os.environ).get("GIT_LITERAL_PATHSPECS") == "1"
    ):
        msg = "git add with literal paths cannot keep linked repositories out"
        raise UnsafeGitCommandError(msg)
    if "--" not in rest:
        if any(not arg.startswith("-") for arg in rest):
            msg = "git add needs -- before its paths"
            raise UnsafeGitCommandError(msg)
        out = [*out, "--", ":/"]
    return [*out, *(f":(exclude,literal,top){link}" for link in links)]


def new_linked_repositories(
    cwd: str | os.PathLike[str], base: str = "HEAD", *, env: dict[str, str] | None = None
) -> list[str]:
    """Links to other repositories that are staged and were not in *base*.

    Call it after staging: a folder the work turned into a repository is
    staged as a link, without its files.
    """
    listed = subprocess.run(  # noqa: S603
        git_argv("ls-tree", "-r", "-z", "--full-tree", base),
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        timeout=60,
    )
    before: set[str] = set()
    if listed.returncode == 0:
        for entry in listed.stdout.split(b"\0"):
            head, _, path = entry.partition(b"\t")
            if head.startswith(_LINK_MODE.encode() + b" ") and path:
                before.add(os.fsdecode(path))
    return [link for link in linked_repositories(cwd, env=env) if link not in before]


_SHORT_NAME = re.compile(r"(?P<stem>[^~]+)~\d+(?:\.(?P<ending>[^.]*))?$")

#: Characters HFS+ ignores in a name, so ``.g\u200cit`` opens ``.git`` there.
_IGNORED_ON_HFS = frozenset(
    "\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u206a\u206b\u206c\u206d\u206e\u206f\ufeff"
)


def loose_name(name: str) -> str:
    """Return *name* as the least strict file system reads it.

    Case, trailing dots and spaces, a ``:`` stream suffix and the characters
    HFS+ ignores are dropped, so two names that open the same entry on macOS
    or Windows compare equal.
    """
    plain = "".join(ch for ch in name if ch not in _IGNORED_ON_HFS)
    return plain.split(":", 1)[0].rstrip(". ").casefold()


def names_git_dir(name: str) -> bool:
    """Return True when a file system may open ``.git`` for the path part *name*.

    Linux opens ``.git`` only for that exact name. macOS and Windows also
    ignore case. Windows ignores trailing dots and spaces, reads ``:`` as the
    start of a stream name and knows the folder by a short name such as
    ``GIT~1``. HFS+ ignores some invisible characters.
    """
    plain = loose_name(name)
    if plain == ".git":
        return True
    short, tilde, number = plain.partition("~")
    return bool(tilde) and short == "git" and number.isdigit()


def may_open(name: str, wanted: str) -> bool:
    """Whether a file system may open the entry *wanted* for the path part *name*.

    Besides :func:`loose_name`, Windows gives a name that is longer than eight
    characters, or that starts with a dot, a short one such as ``VSCODE~1``.
    """
    plain = loose_name(name)
    if plain == wanted or (wanted == ".git" and names_git_dir(name)):
        return True
    short = _SHORT_NAME.match(plain)
    stem, _, ending = wanted.lstrip(".").partition(".")
    if short is None or (short["ending"] or "") != ending[:3]:
        return False
    if not wanted.startswith(".") and len(stem) <= 8 and len(ending) <= 3:
        return False  # short already
    return short["stem"] == stem[:6] or bool(
        # After a few names that begin alike, the middle is a number.
        re.fullmatch(re.escape(stem[:2]) + "[0-9a-f]{4}", short["stem"])
    )


def safe_git_argv(
    cwd: str | os.PathLike[str],
    *args: str,
    env: dict[str, str] | None = None,
    user_hooks: bool = False,
) -> list[str]:
    """Check *cwd* with :func:`check_git_dir`, then return :func:`git_argv`.

    ``git add`` never stages a folder the index records as a link to another
    repository: each one is excluded by its exact path. Pass *env* when the
    command runs with another index, so the links are read from that one.

    Raises:
        UnsafeGitDirError: As :func:`check_git_dir`. It is an ``OSError``, so
            callers that treat a missing git as "not a repository" do the same here.
        UnsafeGitCommandError: For a form of a command that cannot be made safe.
    """
    sandbox_can_write(work_tree_top(cwd), warn=False)
    check_git_dir(cwd)
    return git_argv(*args, user_hooks=user_hooks, cwd=cwd, env=env)
