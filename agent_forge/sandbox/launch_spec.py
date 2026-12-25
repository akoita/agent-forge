"""One description of a Linux OS-sandbox launch, rendered for each launcher.

The bubblewrap sandbox decides every mount, environment variable and
namespace in Python. :class:`LaunchSpec` holds those decisions. It renders as
the ``nsenter`` plus ``bwrap`` argv used today (:func:`to_bwrap_argv`) or as
the JSON contract that the ``forge-sandbox`` binary reads (:func:`to_json`,
RFC-016). Both launchers then run the same decisions, so the differential
tests compare launchers, never policies (#879).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

MountKind = Literal["ro_bind", "bind", "dev_bind", "tmpfs", "ro_tmpfs", "proc", "dev"]

SPEC_VERSION: Final = 1
"""Contract version that ``forge-sandbox exec`` accepts."""

_BWRAP_MOUNT_FLAGS: Final[dict[str, str]] = {
    "ro_bind": "--ro-bind",
    "bind": "--bind",
    "dev_bind": "--dev-bind",
    "tmpfs": "--tmpfs",
    "ro_tmpfs": "--tmpfs",
    "proc": "--proc",
    "dev": "--dev",
}
_SOURCE_KINDS: Final = frozenset({"ro_bind", "bind", "dev_bind"})
_UNSHARE_ORDER: Final[tuple[str, ...]] = ("user", "net", "pid", "ipc", "uts")


@dataclass(frozen=True)
class Mount:
    """One mount inside the sandbox; later mounts cover earlier ones.

    ``ro_tmpfs`` is an empty read-only folder: it hides what is at *dest*.
    ``source_id`` is the device and inode the source must have. Only
    ``forge-sandbox`` reads it; bubblewrap checks its mounts afterwards.
    """

    kind: MountKind
    dest: str
    source: str | None = None
    source_id: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        if self.kind not in _BWRAP_MOUNT_FLAGS:
            msg = f"Unknown mount kind: {self.kind}"
            raise ValueError(msg)
        if (self.source is None) == (self.kind in _SOURCE_KINDS):
            msg = f"Mount kind {self.kind} {'needs' if self.source is None else 'takes no'} source"
            raise ValueError(msg)
        if not self.dest.startswith("/") or (self.source and not self.source.startswith("/")):
            msg = f"Mount paths must be absolute: {self.source} -> {self.dest}"
            raise ValueError(msg)


@dataclass(frozen=True)
class LaunchSpec:
    """Everything a launcher needs to run one command in the sandbox.

    ``unshare`` lists the namespaces to create; ``cgroup`` is created when the
    kernel allows it (bwrap's ``--unshare-cgroup-try``). ``namespace_holder_pid``
    names the process whose user and network namespaces the command joins first.
    """

    argv: tuple[str, ...]
    chdir: str
    env: dict[str, str]
    mounts: tuple[Mount, ...]
    namespace_holder_pid: int | None = None
    unshare: tuple[str, ...] = ("user", "pid", "ipc", "uts", "cgroup")
    disable_nested_userns: bool = True
    remount_root_ro: bool = True
    die_with_parent: bool = True
    new_session: bool = True
    drop_capabilities: bool = True

    def __post_init__(self) -> None:
        if not self.argv:
            msg = "LaunchSpec needs a command"
            raise ValueError(msg)
        unknown = set(self.unshare) - {*_UNSHARE_ORDER, "cgroup"}
        if unknown:
            msg = f"Unknown namespaces: {sorted(unknown)}"
            raise ValueError(msg)


def to_bwrap_argv(
    spec: LaunchSpec,
    *,
    bwrap_path: str,
    seccomp_fd: int,
    nsenter_path: str | None = None,
    extra_options: Sequence[str] = (),
) -> list[str]:
    """The ``nsenter`` and ``bwrap`` argv that runs *spec*.

    *extra_options* are bubblewrap options of this launch that are not part of
    the spec, such as the descriptors of its mount check.

    Raises:
        ValueError: If the spec joins a namespace holder but no ``nsenter`` is given.
    """
    argv = [*_nsenter_prefix(spec, nsenter_path), bwrap_path, *_namespace_flags(spec)]
    argv.append("--clearenv")
    if spec.die_with_parent:
        argv.append("--die-with-parent")
    if spec.new_session:
        argv.append("--new-session")
    for mount in spec.mounts:
        argv.append(_BWRAP_MOUNT_FLAGS[mount.kind])
        if mount.source is not None:
            argv.append(mount.source)
        argv.append(mount.dest)
        if mount.kind == "ro_tmpfs":
            argv.extend(["--remount-ro", mount.dest])
    if spec.remount_root_ro:
        argv.extend(["--remount-ro", "/"])
    argv.extend(["--chdir", spec.chdir])
    for key, value in spec.env.items():
        argv.extend(["--setenv", key, value])
    argv.extend([*extra_options, "--seccomp", str(seccomp_fd), "--", *spec.argv])
    return argv


def _nsenter_prefix(spec: LaunchSpec, nsenter_path: str | None) -> list[str]:
    if spec.namespace_holder_pid is None:
        return []
    if nsenter_path is None:
        msg = "Joining the namespace holder needs nsenter"
        raise ValueError(msg)
    return [
        nsenter_path,
        f"--target={spec.namespace_holder_pid}",
        "--user",
        "--net",
        "--preserve-credentials",
        "--",
    ]


def _namespace_flags(spec: LaunchSpec) -> list[str]:
    flags: list[str] = []
    for name in _UNSHARE_ORDER:
        if name in spec.unshare:
            flags.append(f"--unshare-{name}")
            if name == "user" and spec.disable_nested_userns:
                flags.append("--disable-userns")
    if "cgroup" in spec.unshare:
        flags.append("--unshare-cgroup-try")
    if spec.drop_capabilities:
        flags.extend(["--cap-drop", "ALL"])
    return flags


def to_json(spec: LaunchSpec) -> bytes:
    """The spec as the JSON document ``forge-sandbox exec --spec-fd`` reads."""
    doc = {
        "version": SPEC_VERSION,
        "namespace_holder_pid": spec.namespace_holder_pid,
        "unshare": list(spec.unshare),
        "disable_nested_userns": spec.disable_nested_userns,
        "mounts": [
            {
                "kind": m.kind,
                "dest": m.dest,
                **({"source": m.source} if m.source else {}),
                **({"source_id": list(m.source_id)} if m.source_id else {}),
            }
            for m in spec.mounts
        ],
        "remount_root_ro": spec.remount_root_ro,
        "chdir": spec.chdir,
        "env": spec.env,
        "argv": list(spec.argv),
        "die_with_parent": spec.die_with_parent,
        "new_session": spec.new_session,
        "drop_capabilities": spec.drop_capabilities,
    }
    return json.dumps(doc, separators=(",", ":")).encode()
