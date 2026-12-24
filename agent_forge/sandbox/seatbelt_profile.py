"""Seatbelt (SBPL) profiles for the macOS native sandbox (#480, ADR-039).

The profile starts from ``(deny default)``, as Codex does, and allows only:

- reading system paths, toolchain folders and the workspace;
- writing the workspace (minus protected paths) and one per-session temp folder;
- the network to a single loopback port, the host egress proxy, as Claude
  Code's sandbox-runtime does, so every RFC-008 network mode works through it;
- servers listening only on the user's published ports, or on any port once
  the user allows local servers. Seatbelt's ``localhost`` filter also admits
  ``0.0.0.0``, so a listening server can be reachable from the network; that is
  why listening is off by default, as in sandbox-runtime (#500).

Paths never appear in the profile text. They are passed as ``-D`` parameters
and referenced with ``(param "...")``, so a folder name cannot inject SBPL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

SANDBOX_EXEC: Final[str] = "/usr/bin/sandbox-exec"

#: Read-only system locations every command needs (dyld, shells, frameworks).
SYSTEM_READ_PATHS: Final[tuple[str, ...]] = (
    "/bin",
    "/sbin",
    "/usr",
    "/System",
    "/Library",
    "/Applications/Xcode.app",
    "/opt/homebrew",
    "/opt/local",
    "/nix",
    "/private/etc",
    "/private/var/db/timezone",
    "/private/var/db/dyld",
    "/private/var/select",
    "/private/preboot/Cryptexes",
    "/dev",
)

#: Exact paths whose metadata resolvers stat on the way down.
_ROOT_LITERALS: Final[tuple[str, ...]] = (
    "/",
    "/private",
    "/private/var",
    "/var",
    "/etc",
    "/tmp",  # noqa: S108 - metadata of the symlink only
    "/Users",
)

#: Mach services that libc, DNS-free name lookup and the terminal need.
_MACH_SERVICES: Final[tuple[str, ...]] = (
    "com.apple.system.opendirectoryd.libinfo",
    "com.apple.system.notification_center",
    "com.apple.system.logger",
    "com.apple.logd",
    "com.apple.diagnosticd",
    "com.apple.CoreServices.coreservicesd",
    "com.apple.SecurityServer",
    "com.apple.trustd.agent",
    "com.apple.cfprefsd.daemon",
    "com.apple.cfprefsd.agent",
    "com.apple.lsd.mapdb",
)

_BASE: Final[str] = """(version 1)
(deny default)

; Processes: run and fork, signal only processes in this sandbox.
(allow process-exec)
(allow process-fork)
(allow process-info* (target same-sandbox))
(allow signal (target same-sandbox))
(allow sysctl-read)
(allow pseudo-tty)
(allow file-ioctl
    (literal "/dev/tty")
    (literal "/dev/dtracehelper")
    (regex #"^/dev/ttys[0-9]+$"))
; dyld lists the root folder at start-up; names only, no file contents.
(allow file-read-data (literal "/"))
(allow ipc-posix-sem)
(allow ipc-posix-shm-read-data ipc-posix-shm-write-data ipc-posix-shm-write-create)
(allow iokit-open (iokit-user-client-class "RootDomainUserClient"))

; Devices a shell needs.
(allow file-read* file-write-data
    (literal "/dev/null")
    (literal "/dev/zero")
    (literal "/dev/tty")
    (literal "/dev/dtracehelper")
    (regex #"^/dev/ttys[0-9]+$")
    (regex #"^/dev/fd/[0-9]+$"))
(allow file-read* (literal "/dev/random") (literal "/dev/urandom"))
"""


@dataclass(frozen=True)
class SeatbeltPolicy:
    """What one sandboxed command may touch.

    Attributes:
        workspace: Absolute, resolved project folder. Readable and writable.
        temp_dir: Absolute per-session temp folder. Readable and writable.
        protected: Absolute paths inside the workspace that stay read-only.
        pinned: Absolute paths inside the workspace that cannot be renamed,
            removed or replaced; what they contain stays writable (``.git``).
        read_paths: Extra read-only folders (toolchains, a linked worktree's
            git dir, user ``extra_ro_binds``).
        hidden: Absolute paths inside ``read_paths`` that stay unreadable, such
            as a tool's saved sign-in.
        proxy_port: Loopback port of the egress proxy, or ``None`` for no network.
        allow_loopback_listen: Let servers listen on any port. Seatbelt cannot
            tell loopback from other interfaces here: a server that binds
            ``0.0.0.0`` is reachable from the network, so this is off unless
            the user allows local servers (#500).
        listen_ports: Ports servers may listen on even when
            ``allow_loopback_listen`` is off: the user's published ports.
    """

    workspace: str
    temp_dir: str
    protected: tuple[str, ...] = ()
    pinned: tuple[str, ...] = ()
    read_paths: tuple[str, ...] = ()
    hidden: tuple[str, ...] = ()
    proxy_port: int | None = None
    allow_loopback_listen: bool = False
    listen_ports: tuple[int, ...] = ()
    system_read_paths: tuple[str, ...] = field(default=SYSTEM_READ_PATHS)

    def __post_init__(self) -> None:
        for path in (
            self.workspace,
            self.temp_dir,
            *self.protected,
            *self.pinned,
            *self.read_paths,
            *self.hidden,
        ):
            _require_absolute(path)
        if self.proxy_port is not None and not 0 < self.proxy_port < 65536:
            msg = f"Invalid egress proxy port: {self.proxy_port}"
            raise ValueError(msg)
        for port in self.listen_ports:
            if not isinstance(port, int) or not 0 < port < 65536:
                msg = f"Invalid listen port: {port!r}"
                raise ValueError(msg)


def _require_absolute(path: str) -> None:
    if not path or not Path(path).is_absolute() or "\x00" in path:
        msg = f"Seatbelt paths must be absolute: {path!r}"
        raise ValueError(msg)


def _subpaths(params: dict[str, str], prefix: str, paths: tuple[str, ...]) -> list[str]:
    """Add *paths* to *params* and return the SBPL terms that match them."""
    refs: list[str] = []
    for index, path in enumerate(paths):
        key = f"{prefix}_{index}"
        params[key] = path
        refs.append(f'(subpath (param "{key}"))')
    return refs


def build_profile(policy: SeatbeltPolicy) -> tuple[str, dict[str, str]]:
    """Return the SBPL text and the ``-D`` parameters it references."""
    params: dict[str, str] = {"WORKSPACE": policy.workspace, "TMPDIR": policy.temp_dir}
    lines: list[str] = [_BASE]

    meta_refs = [f'(literal "{p}")' for p in _ROOT_LITERALS]
    for index, path in enumerate(_ancestors(policy)):
        key = f"PARENT_{index}"
        params[key] = path
        meta_refs.append(f'(literal (param "{key}"))')
    lines.append(
        "; Directory metadata on the way to allowed paths.\n(allow file-read-metadata\n    "
        + "\n    ".join(meta_refs)
        + ")"
    )

    read_refs = _subpaths(params, "SYS", policy.system_read_paths)
    read_refs += _subpaths(params, "READ", policy.read_paths)
    read_refs.append('(subpath (param "WORKSPACE"))')
    read_refs.append('(subpath (param "TMPDIR"))')
    lines.append(
        "; Read: system, toolchains, workspace and temp.\n(allow file-read*\n    "
        + "\n    ".join(read_refs)
        + ")"
    )

    hidden_refs = _subpaths(params, "HIDDEN", policy.hidden)
    if hidden_refs:
        # The last rule that matches wins, so this must follow the reads above.
        lines.append(
            "; Never readable: sign-in files inside tool folders.\n(deny file-read*\n    "
            + "\n    ".join(hidden_refs)
            + ")"
        )

    protected_refs: list[str] = []
    for index, path in enumerate(policy.protected):
        key = f"PROTECTED_{index}"
        params[key] = path
        protected_refs.append(f'(require-not (subpath (param "{key}")))')
    for index, path in enumerate(policy.pinned):
        key = f"PINNED_{index}"
        params[key] = path
        protected_refs.append(f'(require-not (literal (param "{key}")))')
    workspace_rule = '(subpath (param "WORKSPACE"))'
    if protected_refs:
        workspace_rule = "(require-all " + workspace_rule + " " + " ".join(protected_refs) + ")"
    lines.append(
        "; Write: the workspace minus protected paths, and the session temp folder.\n"
        f'(allow file-write*\n    {workspace_rule}\n    (subpath (param "TMPDIR")))'
    )

    services = "\n    ".join(f'(global-name "{name}")' for name in _MACH_SERVICES)
    lines.append(f"(allow mach-lookup\n    {services})")

    if policy.proxy_port is not None:
        # The port is a validated int, so it is safe in the profile text.
        lines.append(
            "; Network: only the egress proxy.\n"
            f'(allow network-outbound (remote ip "localhost:{policy.proxy_port}"))'
        )
    if policy.allow_loopback_listen:
        lines.append(
            "; The user allowed local servers on any port.\n"
            '(allow network-bind (local ip "localhost:*"))\n'
            '(allow network-inbound (local ip "localhost:*"))'
        )
    elif policy.listen_ports:
        # Ports are validated ints, so they are safe in the profile text.
        rules = "\n".join(
            f'(allow network-bind (local ip "localhost:{port}"))\n'
            f'(allow network-inbound (local ip "localhost:{port}"))'
            for port in sorted(set(policy.listen_ports))
        )
        lines.append("; Servers may listen on the published ports only.\n" + rules)
    return "\n\n".join(lines) + "\n", params


def _ancestors(policy: SeatbeltPolicy) -> list[str]:
    """Parent folders of every allowed path, so ``realpath`` and ``getcwd`` work."""
    roots = (policy.workspace, policy.temp_dir, *policy.read_paths)
    seen: set[str] = set(_ROOT_LITERALS)
    out: list[str] = []
    for root in roots:
        for parent in Path(root).parents:
            text = str(parent)
            if text not in seen:
                seen.add(text)
                out.append(text)
    return out


def sandbox_exec_argv(policy: SeatbeltPolicy, argv: list[str]) -> list[str]:
    """``sandbox-exec`` argv that runs *argv* under *policy*."""
    profile, params = build_profile(policy)
    out = [SANDBOX_EXEC]
    for key, value in params.items():
        out.extend(["-D", f"{key}={value}"])
    out.extend(["-p", profile, *argv])
    return out
