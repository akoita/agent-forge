"""Seccomp filter for the bubblewrap sandbox, built without native libraries.

The filter is a classic BPF program in the format ``bwrap --seccomp FD``
reads: an array of ``struct sock_filter``. It follows the calls Docker's
default profile refuses to unprivileged containers, and the namespace escapes
that Claude Code's sandbox-runtime and Codex block (ADR-039):

- new namespaces through ``clone`` or ``unshare``, and ``setns``;
- mounting and pivoting filesystems, old and new mount APIs;
- the kernel keyring, BPF, perf events, ``userfaultfd``;
- kernel modules, ``kexec``, reboot, swap, clock changes, ``acct``,
  ``quotactl``, file handles that bypass path checks.

``clone3`` returns ``ENOSYS`` because its flags live in memory a filter cannot
read; the C library then falls back to ``clone``, which is checked. Calls from
another ABI (32-bit x86, x32) are refused, as their numbers differ.
"""

from __future__ import annotations

import errno
import platform
import struct
from typing import Final

# BPF opcodes (linux/filter.h, linux/bpf_common.h).
_LD_W_ABS: Final = 0x20
_JEQ_K: Final = 0x15
_JGE_K: Final = 0x35
_JSET_K: Final = 0x45
_RET_K: Final = 0x06

# Seccomp return values (linux/seccomp.h).
_RET_ALLOW: Final = 0x7FFF0000
_RET_ERRNO: Final = 0x00050000

# Offsets into struct seccomp_data.
_OFF_NR: Final = 0
_OFF_ARCH: Final = 4
_OFF_ARG0_LOW: Final = 16  # little-endian low 32 bits of args[0]

_X32_SYSCALL_BIT: Final = 0x40000000

# CLONE_NEWNS | NEWCGROUP | NEWUTS | NEWIPC | NEWUSER | NEWPID | NEWNET | NEWTIME
_NAMESPACE_FLAGS: Final = (
    0x00020000 | 0x02000000 | 0x04000000 | 0x08000000 | 0x10000000 | 0x20000000 | 0x40000000 | 0x80
)

_ARCH_X86_64: Final = 0xC000003E
_ARCH_AARCH64: Final = 0xC00000B7

_DENIED_NAMES: Final[tuple[str, ...]] = (
    "mount",
    "umount2",
    "pivot_root",
    "setns",
    "open_tree",
    "move_mount",
    "fsopen",
    "fsconfig",
    "fsmount",
    "fspick",
    "mount_setattr",
    "keyctl",
    "add_key",
    "request_key",
    "bpf",
    "perf_event_open",
    "userfaultfd",
    "init_module",
    "finit_module",
    "delete_module",
    "kexec_load",
    "kexec_file_load",
    "reboot",
    "swapon",
    "swapoff",
    "acct",
    "quotactl",
    "open_by_handle_at",
    "name_to_handle_at",
    "settimeofday",
    "clock_settime",
    "adjtimex",
    "syslog",
    "vhangup",
    "lookup_dcookie",
)

# Syscall numbers from asm/unistd_64.h (x86_64) and asm-generic/unistd.h (aarch64).
_TABLES: Final[dict[str, dict[str, int]]] = {
    "x86_64": {
        "mount": 165,
        "umount2": 166,
        "pivot_root": 155,
        "setns": 308,
        "open_tree": 428,
        "move_mount": 429,
        "fsopen": 430,
        "fsconfig": 431,
        "fsmount": 432,
        "fspick": 433,
        "mount_setattr": 442,
        "keyctl": 250,
        "add_key": 248,
        "request_key": 249,
        "bpf": 321,
        "perf_event_open": 298,
        "userfaultfd": 323,
        "init_module": 175,
        "finit_module": 313,
        "delete_module": 176,
        "kexec_load": 246,
        "kexec_file_load": 320,
        "reboot": 169,
        "swapon": 167,
        "swapoff": 168,
        "acct": 163,
        "quotactl": 179,
        "open_by_handle_at": 304,
        "name_to_handle_at": 303,
        "settimeofday": 164,
        "clock_settime": 227,
        "adjtimex": 159,
        "syslog": 103,
        "vhangup": 153,
        "lookup_dcookie": 212,
        "clone": 56,
        "unshare": 272,
        "clone3": 435,
    },
    "aarch64": {
        "mount": 40,
        "umount2": 39,
        "pivot_root": 41,
        "setns": 268,
        "open_tree": 428,
        "move_mount": 429,
        "fsopen": 430,
        "fsconfig": 431,
        "fsmount": 432,
        "fspick": 433,
        "mount_setattr": 442,
        "keyctl": 219,
        "add_key": 217,
        "request_key": 218,
        "bpf": 280,
        "perf_event_open": 241,
        "userfaultfd": 282,
        "init_module": 105,
        "finit_module": 273,
        "delete_module": 106,
        "kexec_load": 104,
        "kexec_file_load": 294,
        "reboot": 142,
        "swapon": 224,
        "swapoff": 225,
        "acct": 89,
        "quotactl": 60,
        "open_by_handle_at": 265,
        "name_to_handle_at": 264,
        "settimeofday": 170,
        "clock_settime": 112,
        "adjtimex": 171,
        "syslog": 116,
        "vhangup": 58,
        "lookup_dcookie": 18,
        "clone": 220,
        "unshare": 97,
        "clone3": 435,
    },
}

_ARCH_IDS: Final[dict[str, int]] = {"x86_64": _ARCH_X86_64, "aarch64": _ARCH_AARCH64}
_MACHINE_ALIASES: Final[dict[str, str]] = {"amd64": "x86_64", "arm64": "aarch64"}

DENIED_SYSCALLS: Final[tuple[str, ...]] = _DENIED_NAMES
"""Calls that always fail with ``EPERM`` inside the sandbox."""


def native_arch() -> str | None:
    """Return the seccomp table name for this CPU, or ``None`` if unsupported."""
    machine = platform.machine().lower()
    machine = _MACHINE_ALIASES.get(machine, machine)
    return machine if machine in _TABLES else None


def build_filter(arch: str | None = None) -> bytes:
    """Return the BPF program for *arch* (default: this CPU).

    Raises:
        ValueError: When no syscall table exists for the architecture.
    """
    name = arch or native_arch()
    if name is None or name not in _TABLES:
        msg = f"No seccomp filter for CPU architecture {platform.machine()!r}"
        raise ValueError(msg)
    table = _TABLES[name]

    # Each entry: (opcode, jump-if-true label, jump-if-false label, k). Labels
    # are "next" or the names of the return blocks at the end.
    prog: list[tuple[int, str, str, int]] = [
        (_LD_W_ABS, "next", "next", _OFF_ARCH),
        (_JEQ_K, "next", "deny", _ARCH_IDS[name]),
        (_LD_W_ABS, "next", "next", _OFF_NR),
    ]
    if name == "x86_64":
        prog.append((_JGE_K, "deny", "next", _X32_SYSCALL_BIT))
    prog.extend((_JEQ_K, "deny", "next", table[call]) for call in _DENIED_NAMES)
    prog.append((_JEQ_K, "flags", "next", table["clone"]))
    prog.append((_JEQ_K, "flags", "next", table["unshare"]))
    prog.append((_JEQ_K, "enosys", "next", table["clone3"]))
    prog.append((_RET_K, "next", "next", _RET_ALLOW))
    labels = {"flags": len(prog)}
    prog.append((_LD_W_ABS, "next", "next", _OFF_ARG0_LOW))
    prog.append((_JSET_K, "deny", "next", _NAMESPACE_FLAGS))
    prog.append((_RET_K, "next", "next", _RET_ALLOW))
    labels["deny"] = len(prog)
    prog.append((_RET_K, "next", "next", _RET_ERRNO | errno.EPERM))
    labels["enosys"] = len(prog)
    prog.append((_RET_K, "next", "next", _RET_ERRNO | errno.ENOSYS))

    out = bytearray()
    for index, (code, jt, jf, k) in enumerate(prog):
        out += struct.pack("<HBBI", code, _offset(jt, index, labels), _offset(jf, index, labels), k)
    return bytes(out)


def _offset(label: str, index: int, labels: dict[str, int]) -> int:
    if label == "next":
        return 0
    jump = labels[label] - index - 1
    if not 0 <= jump <= 255:  # pragma: no cover - the program is far shorter
        msg = "seccomp jump out of range"
        raise ValueError(msg)
    return jump
