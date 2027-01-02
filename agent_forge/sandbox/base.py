"""Sandbox base class — abstract interface for isolated execution environments.

Defines the contract that tools use to interact with the sandbox,
plus SandboxConfig and SandboxState.
"""

from __future__ import annotations

import contextlib
import functools
import ipaddress
import os
import posixpath
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge import contained_files
from agent_forge.sandbox.cache_folders import new_cache_folder
from agent_forge.sandbox.protected_links import follow

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from agent_forge.sandbox.network_policy import EgressPolicy
    from agent_forge.sandbox.ports import PortStream
    from agent_forge.sandbox.sessions import SessionSnapshot

_SENSITIVE_BIND_SEGMENTS: frozenset[str] = frozenset(
    {
        ".ssh",
        ".aws",
        ".gnupg",
        ".kube",
        ".agent-forge",
        ".netrc",
        ".git-credentials",
    }
)
_SENSITIVE_BIND_SUFFIXES: tuple[tuple[str, ...], ...] = (
    (".config", "gcloud"),
    (".docker", "config.json"),
)


def validate_ro_bind_path(raw_path: str) -> str:
    """Validate an extra read-only bind path and reject credential directories."""
    cleaned = raw_path.strip()
    if not cleaned:
        msg = "Read-only bind path cannot be empty"
        raise ValueError(msg)
    if not cleaned.startswith(("/", "~")):
        msg = f"Read-only bind path must be absolute or '~'-prefixed: '{raw_path}'"
        raise ValueError(msg)
    resolved = Path(cleaned).expanduser().resolve()
    home_dir = Path.home().resolve()
    if resolved == home_dir:
        msg = "Refusing to mount entire user home directory into sandbox"
        raise ValueError(msg)
    parts = resolved.parts
    if any(seg in parts for seg in _SENSITIVE_BIND_SEGMENTS):
        msg = f"Refusing to mount sensitive credential path: '{raw_path}'"
        raise ValueError(msg)
    for suffix in _SENSITIVE_BIND_SUFFIXES:
        for idx in range(len(parts) - len(suffix) + 1):
            if parts[idx : idx + len(suffix)] == suffix:
                msg = f"Refusing to mount sensitive credential path: '{raw_path}'"
                raise ValueError(msg)
    return str(resolved)


#: Workspace paths the sandbox mounts read-only, because tools on the host run
#: what they hold: git runs hooks and config commands at the user's next commit,
#: and editors run task files when the folder opens. Objects and refs stay
#: writable, so the agent can still commit. A project's hook file and plugin
#: folders start host commands once the user allows them, so the agent must
#: not be the one who writes them.
PROTECTED_WORKSPACE_PATHS: tuple[str, ...] = (
    ".git/hooks",
    ".git/config",
    ".vscode",
    ".idea",
    ".agent-forge/hooks.json",
    ".agent-forge/plugins",
    ".agents/plugins",
)


def protected_workspace_path(rel: str) -> str:
    """The entry of :data:`PROTECTED_WORKSPACE_PATHS` that *rel* is or lies in, or ``""``.

    Each part is compared as the least strict disk reads it: macOS and Windows
    ignore case, and Windows ignores trailing dots and spaces and gives a long
    name a short one.
    """
    from agent_forge.host_git import may_open

    parts = posixpath.normpath(rel).split("/")
    for path in PROTECTED_WORKSPACE_PATHS:
        wanted = path.split("/")
        if len(parts) >= len(wanted) and all(map(may_open, parts, wanted)):
            return path
    return ""


def refuse_disk_that_ignores_case(repo_path: str) -> None:
    """Refuse to start a sandbox whose read-only mounts would not hold.

    The bubblewrap and Docker backends protect :data:`PROTECTED_WORKSPACE_PATHS`
    by mounting each path read-only at its own name. A disk that ignores upper
    and lower case opens the same file under another spelling, which no mount
    covers. No setting turns this check off.

    Raises:
        SandboxStartupError: *repo_path* is on such a disk.
    """
    from agent_forge.host_git import disk_ignores_case
    from agent_forge.llm.errors import SandboxStartupError

    if disk_ignores_case(repo_path):
        msg = (
            f"{repo_path} is on a disk that ignores upper and lower case, such as a "
            "Windows drive or a default macOS volume, so the sandbox cannot protect "
            "the project's git settings there. Move the project to a disk that keeps "
            "them apart, such as your Linux home folder, and open it from there."
        )
        raise SandboxStartupError(msg)


#: Git metadata the sandbox mounts read-only as well. Host git reads each linked
#: worktree's private dir and the per-worktree config from the main ``.git``.
#: Agent Forge itself adds worktrees here, so changes are not reported to the user.
#: ``.git/modules`` holds the settings and hooks of linked repositories, which the
#: user's own git and editor read as well.
GIT_METADATA_PATHS: tuple[str, ...] = (".git/worktrees", ".git/config.worktree", ".git/modules")


_MAX_GIT_SETTINGS_BYTES = 1024 * 1024


def _prepare_git_metadata(root: Path) -> None:
    """Create the git metadata a read-only mount needs, so the agent cannot be first.

    Only inside an existing ``.git`` folder, where git ignores each empty entry.
    The folder is opened once without following links, and everything is made in it.
    Rights its owner lacks on it are given back for that moment.
    """
    try:
        with (
            contained_files.owner_rights(root, ".git/config"),
            contained_files.open_parent(root, ".git/config") as (git_dir, config),
        ):
            for name in ("hooks", "worktrees", "modules"):
                with contextlib.suppress(OSError):  # already there, as a rule
                    os.mkdir(name, dir_fd=git_dir)
            if _may_read_worktree_settings(git_dir, config):
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                with contextlib.suppress(OSError):
                    os.close(os.open("config.worktree", flags, 0o666, dir_fd=git_dir))
    except OSError:
        # No .git folder: a linked worktree, a link, or a project without git.
        # Or one of another user that is closed to this one, commands included.
        return


def _may_read_worktree_settings(git_dir: int, config: str) -> bool:
    """Whether git may read ``config.worktree``: only when an extension is on.

    Settings that cannot be read here, such as a link or a huge file, may turn it on.
    """
    try:
        text = contained_files.read_entry(
            git_dir, config, ".git/config", max_bytes=_MAX_GIT_SETTINGS_BYTES
        )
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return b"worktreeconfig" in text.lower()


def pinned_git_marker(repo_path: str) -> tuple[str, bool] | None:
    """The workspace's own ``.git`` as ``(host path, is_dir)``, or ``None``.

    Backends mount it at its own path so the agent cannot rename, remove or
    replace it: a ``.git`` directory stays writable (commits still work) but
    becomes a mount point, and a ``.git`` file (a linked worktree) is read-only.
    Otherwise the agent could swap in a git dir whose config runs programs
    when git next runs on the host. Calling this also tells
    :mod:`agent_forge.host_git` which ``.git`` the folder had before the
    sandbox could write it.
    """
    from agent_forge.host_git import remember_git_dir
    from agent_forge.host_programs import sandbox_can_write

    sandbox_can_write(repo_path)
    remember_git_dir(repo_path)
    marker = Path(repo_path) / ".git"
    if marker.is_symlink() or not marker.exists():
        return None
    return str(marker), marker.is_dir()


def protected_workspace_paths(repo_path: str) -> list[tuple[str, str]]:
    """Return ``(host path, relative path)`` for each protected path that exists.

    A missing path is skipped: mounting it would create it in the user's folder.
    Only inside ``.git`` are missing folders created first, empty. The ``.git`` of
    each folder that holds another repository on record follows them.

    A path that is a link, or is reached through one, stands for the place it
    leads to. Outside the project a sandbox cannot write, so nothing is needed.
    The link itself is compared after each command.

    Raises:
        SandboxStartupError: A path cannot be looked at, so nobody can tell
            whether there is something to protect.
    """
    from agent_forge.linked_folders import linked_git_entries

    root = Path(repo_path)
    _prepare_git_metadata(root)
    places = (follow(root, rel) for rel in (*PROTECTED_WORKSPACE_PATHS, *GIT_METADATA_PATHS))
    found = dict.fromkeys(found.place for found in places if found.place and found.exists)
    found.update(dict.fromkeys(linked_git_entries(repo_path)))
    return [(str(root / rel), rel) for rel in found]


def pinned_parents(repo_path: str, protected: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Return ``(host path, relative path)`` of each folder on the way to a *protected* path.

    Backends mount it, writable, at its own path, as they do with ``.git``
    (:func:`pinned_git_marker`). A folder comes before those in it.

    Args:
        repo_path: The workspace on the host.
        protected: What :func:`protected_workspace_paths` returned.
    """
    names = {
        "/".join(parts[:depth])
        for parts in (rel.split("/") for _, rel in protected)
        if parts[0] != ".git"
        for depth in range(1, len(parts))
    }
    folders = ((Path(repo_path) / name, name) for name in sorted(names))
    return [(str(host), name) for host, name in folders if not host.is_symlink()]


def linked_worktree_git_dir(repo_path: str) -> str | None:
    """Return the shared ``.git`` directory of a linked git worktree, or ``None``.

    A linked worktree's ``.git`` is a file that points at a host path, such as
    ``gitdir: /repo/.git/worktrees/name``. Inside a sandbox that path does not
    exist, so git fails. Mounting the returned directory read-only at the same
    path lets ``git status``, ``git diff`` and ``git log`` work; writes such as
    commits still fail, and the harness commits the worker's changes itself.
    """
    marker = Path(repo_path) / ".git"
    if not marker.is_file():
        return None
    try:
        first_line = marker.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError, UnicodeDecodeError):
        return None
    if not first_line.startswith("gitdir:"):
        return None
    gitdir = Path(first_line.removeprefix("gitdir:").strip())
    if not gitdir.is_absolute():
        gitdir = (marker.parent / gitdir).resolve()
    commondir_file = gitdir / "commondir"
    try:
        common_raw = commondir_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    common = Path(common_raw)
    if not common.is_absolute():
        common = (gitdir / common).resolve()
    if not common.is_dir():
        return None
    try:
        return validate_ro_bind_path(str(common))
    except ValueError:
        return None


_SENSITIVE_ENV_SUFFIXES: tuple[str, ...] = (
    "_API_KEY",
    "_SECRET",
    "_SECRET_KEY",
    "_ACCESS_KEY",
    "_TOKEN",
    "_PASSWORD",
)
_SENSITIVE_ENV_EXACT: frozenset[str] = frozenset(
    {
        "GOOGLE_APPLICATION_CREDENTIALS",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    }
)


def sanitize_sandbox_env(env_vars: dict[str, str]) -> dict[str, str]:
    """Strip host/cloud credential variables before injecting env into a sandbox."""
    sanitized: dict[str, str] = {}
    for key, value in env_vars.items():
        upper = key.upper()
        if upper in _SENSITIVE_ENV_EXACT or upper.endswith(_SENSITIVE_ENV_SUFFIXES):
            continue
        sanitized[key] = value
    return sanitized


_CACHE_ENV_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("HOME", "/cache/home"),
    ("XDG_CACHE_HOME", "/cache/xdg"),
    ("PIP_CACHE_DIR", "/cache/pip"),
    ("NPM_CONFIG_CACHE", "/cache/npm"),
    ("YARN_CACHE_FOLDER", "/cache/yarn"),
    ("PNPM_HOME", "/cache/pnpm-home"),
    ("PNPM_STORE_DIR", "/cache/pnpm-store"),
    ("GOCACHE", "/cache/go-build"),
    ("GOMODCACHE", "/cache/go-mod"),
    ("CARGO_HOME", "/cache/cargo"),
    ("GRADLE_USER_HOME", "/cache/gradle"),
    ("MISE_DATA_DIR", "/cache/mise"),
    ("MISE_CACHE_DIR", "/cache/mise-cache"),
    ("MISE_CONFIG_DIR", "/cache/mise-config"),
)

_SETUP_CACHE_SUBDIRS: tuple[str, ...] = ("home", "xdg", "mise", "mise-cache", "mise-config", "tmp")

CACHE_TEMP_DIR = "/cache/tmp"
"""Scratch folder next to the package caches: files there can be run."""


#: Set in every sandbox: commands must not leave build caches in the user's project,
#: where they would show up as changes to review (#563). A project may override it.
WORKSPACE_CLEAN_ENV: tuple[tuple[str, str], ...] = (("PYTHONDONTWRITEBYTECODE", "1"),)


def apply_sandbox_cache_env(env: dict[str, str], *, use_cache: bool) -> None:
    """Populate default cache or offline writable ``HOME`` environment variables."""
    for key, value in WORKSPACE_CLEAN_ENV:
        env.setdefault(key, value)
    if use_cache:
        for key, value in _CACHE_ENV_DEFAULTS:
            env.setdefault(key, value)
    else:
        env.setdefault("HOME", "/tmp/home")  # noqa: S108
        env.setdefault("XDG_CACHE_HOME", "/tmp/xdg")  # noqa: S108


def create_setup_cache_dir() -> str:
    """Create a temporary host directory mounted at ``/cache`` across setup and agent phases."""
    cache_dir = new_cache_folder()
    for subdir in _SETUP_CACHE_SUBDIRS:
        (cache_dir / subdir).mkdir(parents=True, exist_ok=True)
    return str(cache_dir)


class SandboxState(Enum):
    """Container lifecycle state."""

    IDLE = "idle"
    RUNNING = "running"
    STOPPED = "stopped"


@dataclass(frozen=True)
class PortMapping:
    """Validated host-to-container loopback port publication mapping."""

    host_ip: str
    host_port: int
    container_port: int
    protocol: str = "tcp"


def _parse_port_number(raw: str) -> int:
    stripped = raw.strip()
    if not stripped.isdigit():
        msg = f"Invalid port number: '{raw}'"
        raise ValueError(msg)
    port = int(stripped)
    if not 1 <= port <= 65535:
        msg = f"Port out of range (1-65535): {port}"
        raise ValueError(msg)
    return port


def _split_port_spec_host(address_part: str) -> tuple[str, int, int]:
    if address_part.startswith("["):
        end_idx = address_part.find("]")
        if end_idx == -1 or len(address_part) <= end_idx + 2 or address_part[end_idx + 1] != ":":
            msg = f"Invalid bracketed IPv6 port mapping: '{address_part}'"
            raise ValueError(msg)
        host_ip = address_part[1:end_idx]
        ipaddress.ip_address(host_ip)
        port_parts = address_part[end_idx + 2 :].split(":")
        if len(port_parts) != 2:
            msg = f"Expected [host_ip]:host_port:container_port in '{address_part}'"
            raise ValueError(msg)
        return host_ip, _parse_port_number(port_parts[0]), _parse_port_number(port_parts[1])

    parts = address_part.split(":")
    if len(parts) == 1:
        port = _parse_port_number(parts[0])
        return "127.0.0.1", port, port
    if len(parts) == 2:
        return "127.0.0.1", _parse_port_number(parts[0]), _parse_port_number(parts[1])
    if len(parts) == 3:
        host_ip = parts[0].strip()
        ipaddress.ip_address(host_ip)
        return host_ip, _parse_port_number(parts[1]), _parse_port_number(parts[2])
    msg = f"Invalid port mapping format: '{address_part}'"
    raise ValueError(msg)


def parse_published_port(spec: str) -> PortMapping:
    """Parse a port publication string such as ``8080:3000`` or ``127.0.0.1:8080:3000/tcp``."""
    cleaned = spec.strip()
    if not cleaned:
        msg = "Port mapping specification cannot be empty"
        raise ValueError(msg)

    protocol = "tcp"
    address_part = cleaned
    if "/" in cleaned:
        if cleaned.count("/") > 1:
            msg = f"Invalid port protocol suffix in '{spec}'"
            raise ValueError(msg)
        address_part, raw_proto = cleaned.split("/", 1)
        protocol = raw_proto.strip().lower()
        if protocol not in {"tcp", "udp"}:
            msg = f"Unsupported port protocol '{raw_proto}' (expected tcp or udp)"
            raise ValueError(msg)

    host_ip, host_port, container_port = _split_port_spec_host(address_part)
    return PortMapping(
        host_ip=host_ip,
        host_port=host_port,
        container_port=container_port,
        protocol=protocol,
    )


def parse_published_ports(specs: Sequence[str]) -> dict[str, tuple[str, int]]:
    """Parse published port specs into Docker SDK ``ports`` bindings."""
    bindings: dict[str, tuple[str, int]] = {}
    for spec in specs:
        mapping = parse_published_port(spec)
        key = f"{mapping.container_port}/{mapping.protocol}"
        if key in bindings:
            msg = f"Duplicate published container port binding: {key}"
            raise ValueError(msg)
        bindings[key] = (mapping.host_ip, mapping.host_port)
    return bindings


#: Environment variable that sets the Docker container runtime (``runsc`` for gVisor).
RUNTIME_ENV_VAR = "AGENT_FORGE_SANDBOX_RUNTIME"
#: The gVisor runtime name ``runsc install`` registers with Docker.
GVISOR_RUNTIME = "runsc"
_RUNTIME_NAME = re.compile(r"^(runc|runsc(-[a-z0-9]+)*)$")


def validate_container_runtime(value: str) -> str:
    """Return *value* stripped, or raise ``ValueError`` for an unsupported runtime.

    Empty keeps Docker's default runtime. ``runc`` names it explicitly.
    ``runsc``, or a ``runsc-<variant>`` name such as ``runsc-kvm``, selects gVisor.
    """
    cleaned = value.strip()
    if cleaned and not _RUNTIME_NAME.match(cleaned):
        msg = (
            f"Unsupported sandbox runtime {cleaned!r}: use an empty value (Docker's default), "
            "'runc', or 'runsc' (gVisor)."
        )
        raise ValueError(msg)
    return cleaned


def default_container_runtime() -> str:
    """The runtime from ``AGENT_FORGE_SANDBOX_RUNTIME``, so every sandbox honors it."""
    return validate_container_runtime(os.environ.get(RUNTIME_ENV_VAR, ""))


@dataclass
class SandboxConfig:
    """Configuration for a sandbox container."""

    backend: str = "docker"
    image: str = "agent-forge-sandbox:latest"
    runtime: str = field(default_factory=default_container_runtime)
    """Docker container runtime; ``runsc`` runs the container under gVisor (#295)."""
    toolchain: str = "auto"
    dockerfile: str = ""
    build_context: str = ""
    build_args: dict[str, str] = field(default_factory=dict)
    build_target: str | None = None
    setup_command: str = ""
    toolchain_pins: list[str] = field(default_factory=list)
    """``tool@version`` specs installed with mise before the session (#478)."""
    setup_timeout_seconds: int = 300
    workspace_path: str = "/workspace"
    cpu_limit: float = 1.0
    memory_limit: str = "2g"
    timeout_seconds: int = 300
    network_enabled: bool = False
    writable_cache_mounts: bool = False
    mount_host_toolchains: bool = True
    extra_ro_binds: list[str] = field(default_factory=list)
    allowed_egress_domains: list[str] = field(default_factory=list)
    network_mode: str = ""
    """``off``, ``registries``, ``allowlist`` or ``open`` (RFC-008); ``""`` derives it
    from ``network_enabled`` and ``allowed_egress_domains``."""
    published_ports: list[str] = field(default_factory=list)
    env_vars: dict[str, str] = field(default_factory=dict)
    session_max_duration_seconds: int = 0
    """Lifetime cap for background terminal sessions; 0 means ``timeout_seconds``."""
    allow_local_servers: bool = False
    """macOS Seatbelt only: let servers listen on any port (#500). Other backends
    keep servers in the sandbox's own network namespace."""
    remote_provider: str = ""
    """Remote backend only: the provider that starts the machine, such as ``e2b`` (#294)."""
    remote_template: str = ""
    """Remote backend only: the provider's machine image or template; empty uses its default."""
    remote_lifetime_seconds: int = 3600
    """Remote backend only: the provider deletes the machine after this many seconds."""
    remote_options: dict[str, str] = field(default_factory=dict)
    """Remote backend only: provider-specific settings, checked against the
    provider's declared option names (#539). Credentials stay in the host environment."""

    git_folders: dict[str, str] = field(default_factory=dict)
    """Folder in the workspace -> a git folder on the host, made for this sandbox alone
    and shown writable at ``<folder>/.git``. Docker and bubblewrap only."""

    check_timeout_seconds: int = 0
    """Longest the check of finished work may run; 0 means ``timeout_seconds``."""

    launcher: str = "bwrap"
    """Linux OS sandbox only: ``bwrap``, or ``forge`` for the Rust launcher (RFC-016)."""
    devcontainer_skipped: list[str] = field(default_factory=list)
    """Setup settings of the project's devcontainer that were not applied (#983)."""

    @property
    def check_timeout_cap_seconds(self) -> int:
        """Longest the check of finished work may run: never less than a command."""
        return max(self.timeout_seconds, self.check_timeout_seconds)

    @property
    def session_duration_cap_seconds(self) -> int:
        """Longest a background terminal session (dev server, watcher) may run."""
        return self.session_max_duration_seconds or self.timeout_seconds


@dataclass
class ExecResult:
    """Result of executing a command inside the sandbox."""

    exit_code: int
    stdout: str
    stderr: str


SECRET_MASK = "***REDACTED***"  # noqa: S105 — the mask, not a secret


def mask_secrets(text: str, secrets: Iterable[str]) -> str:
    """Replace each of *secrets* in *text* with :data:`SECRET_MASK`."""
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, SECRET_MASK)
    return text


class Sandbox(ABC):
    """Abstract base class for sandbox execution environments."""

    #: True when every process a command started ends with that command.
    ends_commands: bool = False

    #: Project paths that every command since the start found mounted read-only,
    #: relative to the project. ``None`` while no command could write the project.
    read_only_paths: frozenset[str] | None = frozenset()

    def _note_read_only(self, paths: Iterable[str]) -> None:
        """Record the read-only mounts of one command, or of the container."""
        now = frozenset(paths)
        self.read_only_paths = now if self.read_only_paths is None else self.read_only_paths & now

    async def commands_left(self) -> bool | None:
        """Whether a process of an earlier command still runs; ``None`` when unknown."""
        return False if self.ends_commands else None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Mask the sandbox's own credentials in every ``exec`` result (#753).

        Checks, diagnostics and tools all read command output; masking it here
        covers each of them, whichever backend runs the command.
        """
        super().__init_subclass__(**kwargs)
        raw = cls.__dict__.get("exec")
        if raw is None or getattr(raw, "_masks_secrets", False):
            return

        @functools.wraps(raw)
        async def exec_masked(self: Sandbox, command: str, **options: Any) -> ExecResult:
            result: ExecResult = await raw(self, command, **options)
            secrets = self.secret_values()
            if not secrets:
                return result
            return replace(
                result,
                stdout=mask_secrets(result.stdout, secrets),
                stderr=mask_secrets(result.stderr, secrets),
            )

        exec_masked._masks_secrets = True  # type: ignore[attr-defined]
        cls.exec = exec_masked  # type: ignore[method-assign]

    @abstractmethod
    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Create and start the sandbox container with the repo mounted.

        Args:
            repo_path: Local path to the repository to mount.
            config: Sandbox configuration. Defaults to ``SandboxConfig()``.
        """
        ...

    @abstractmethod
    async def exec(
        self,
        command: str,
        *,
        timeout_seconds: int = 30,
    ) -> ExecResult:
        """Execute a shell command inside the sandbox.

        Args:
            command: Shell command to execute.
            timeout_seconds: Max time to wait for the command.

        Returns:
            ExecResult with exit_code, stdout, and stderr.
        """
        ...

    @abstractmethod
    async def read_file(self, path: str) -> str:
        """Read the contents of a file inside the sandbox.

        Args:
            path: Absolute path inside the sandbox.

        Returns:
            File contents as a string.

        Raises:
            FileNotFoundError: If the file does not exist.
        """
        ...

    @abstractmethod
    async def write_file(self, path: str, content: str) -> None:
        """Write content to a file inside the sandbox.

        Creates parent directories if needed.

        Args:
            path: Absolute path inside the sandbox.
            content: File content to write.
        """
        ...

    @abstractmethod
    async def stop(self) -> None:
        """Stop and remove the sandbox container."""
        ...

    @abstractmethod
    async def is_alive(self) -> bool:
        """Check if the sandbox is still running."""
        ...

    def secret_values(self) -> tuple[str, ...]:
        """Credentials this sandbox hands its processes, such as the egress proxy's.

        Tool output is masked with :func:`mask_secrets` before the model, the
        transcript or a client sees it, so a process that prints its
        environment or a generated settings file does not leak them (#753).
        """
        proxy = getattr(self, "_egress_proxy", None)
        values = getattr(proxy, "secret_values", ())
        return tuple(v for v in values if isinstance(v, str) and v)

    @property
    def host_workspace_path(self) -> str | None:
        """Return the resolved host-side path mounted at workspace_path, if any."""
        return None

    @property
    def workspace_root(self) -> str:
        """Where the project folder appears to commands (``/workspace`` by default).

        The macOS sandbox cannot remount folders, so it returns the project's
        real path (#480).
        """
        config = getattr(self, "_config", None)
        root = getattr(config, "workspace_path", None)
        return root if isinstance(root, str) and root.startswith("/") else "/workspace"

    async def start_session(
        self,
        command: str,
        *,
        pty: bool = True,
        max_duration_seconds: int | None = None,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Start a resumable PTY or pipe session inside the sandbox."""
        del command, pty, max_duration_seconds, wait_seconds, max_bytes
        msg = f"{type(self).__name__} does not support interactive terminal sessions"
        raise NotImplementedError(msg)

    async def poll_session(
        self,
        session_id: str,
        *,
        wait_seconds: float = 0.5,
        offset: int | None = None,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Poll a terminal session for new or paginated output."""
        del session_id, wait_seconds, offset, max_bytes
        msg = f"{type(self).__name__} does not support interactive terminal sessions"
        raise NotImplementedError(msg)

    async def write_session(
        self,
        session_id: str,
        data: str,
        *,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Write input to a running terminal session and return recent output."""
        del session_id, data, wait_seconds, max_bytes
        msg = f"{type(self).__name__} does not support interactive terminal sessions"
        raise NotImplementedError(msg)

    async def cancel_session(self, session_id: str) -> SessionSnapshot:
        """Terminate a running terminal session and clean up its process group."""
        del session_id
        msg = f"{type(self).__name__} does not support interactive terminal sessions"
        raise NotImplementedError(msg)

    async def list_sessions(self) -> list[SessionSnapshot]:
        """List snapshots of tracked terminal sessions."""
        return []

    async def listening_ports(self) -> set[int]:
        """TCP ports that servers inside this sandbox listen on."""
        return set()

    async def open_port(self, port: int) -> PortStream:
        """Open a byte stream to *port* inside the sandbox, even with the network off.

        Raises:
            NotImplementedError: The backend cannot reach sandbox ports.
            ConnectionError: Nothing answers on *port*.
        """
        del port
        msg = f"{type(self).__name__} cannot forward sandbox ports"
        raise NotImplementedError(msg)

    async def stop_listener(self, port: int) -> bool:
        """Stop the processes that listen on *port* inside the sandbox.

        Returns:
            ``True`` when a process was stopped, ``False`` when none listened.

        Raises:
            NotImplementedError: The backend cannot stop sandbox servers.
        """
        del port
        msg = f"{type(self).__name__} cannot stop sandbox servers"
        raise NotImplementedError(msg)

    @property
    def network_mode(self) -> str:
        """The network mode in force; backends without live modes report ``off``."""
        return "off"

    def describe(self) -> dict[str, str]:
        """Where commands run, for clients to show: ``backend`` and a ``label``."""
        name = type(self).__name__.removesuffix("Sandbox").lower()
        return {"backend": name, "label": name}

    def network_activity(self) -> dict[str, float] | None:
        """Whether network data still moves: ``None`` when no egress proxy sees it.

        Keys: ``received_bytes``, ``open_connections`` and, once data moved,
        ``idle_seconds`` since the last of it.
        """
        activity = getattr(getattr(self, "_egress_proxy", None), "activity", None)
        return activity() if callable(activity) else None

    def refused_hosts(self) -> list[str]:
        """Hosts the egress proxy refused so far, oldest first, repeats included."""
        found = getattr(getattr(self, "_egress_proxy", None), "blocked_requests", None)
        return list(found) if isinstance(found, list) else []

    def network_status(self) -> dict[str, object]:
        """Network mode, reachable hosts and request counts, for clients to show."""
        return {"mode": self.network_mode, "hosts": [], "requests": 0, "blocked": []}

    @property
    def supports_network_modes(self) -> bool:
        """Whether :meth:`set_network_mode` can change the network while running."""
        return False

    async def set_network_mode(
        self, mode: str, *, extra_domains: Sequence[str] = ()
    ) -> EgressPolicy | None:
        """Change the network mode of the running sandbox (RFC-008).

        Raises:
            NotImplementedError: The backend cannot enforce network modes.
        """
        del mode, extra_domains
        msg = f"{type(self).__name__} cannot change its network mode"
        raise NotImplementedError(msg)

    async def close_all_sessions(self) -> None:  # noqa: B027 - default no-op for sandboxes without sessions
        """Cancel all active terminal sessions on sandbox shutdown."""
