"""One network namespace per bubblewrap sandbox, shared by all its commands.

A small holder process runs in its own user and network namespace with only
loopback up. Every sandbox command joins that namespace through ``nsenter``,
so servers started by one command are reachable from the next, and nothing
reaches the host network, the host's loopback services or abstract Unix
sockets (ADR-039, #477).

The holder also hands sockets back to Agent Forge over a control socket:

- a listening socket on the namespace's loopback, which the egress proxy
  serves from the host, so the proxy is the sandbox's only way out;
- a socket connected to a port inside the namespace, which the Studio
  preview tunnel and published ports relay to.

The holder runs trusted code only (the script below), never agent commands.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import subprocess
import sys
import threading
from typing import Final

from agent_forge.host_programs import find_program
from agent_forge.llm.errors import SandboxStartupError

_HOLDER_SCRIPT: Final[str] = r"""
import os, socket, struct, sys
ctl = socket.socket(fileno=int(sys.argv[1]))
ctl.sendall(struct.pack("<i", os.getpid()))
while True:
    req = ctl.recv(8)
    if len(req) < 8:
        break
    op, port = struct.unpack("<4sI", req)
    try:
        if op == b"LIST":
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", 0))
            s.listen(128)
        elif op == b"CONN":
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=5)
            except OSError:
                s = socket.create_connection(("::1", port), timeout=5)
            s.settimeout(None)
        else:
            raise OSError("unknown request")
        socket.send_fds(ctl, [b"ok"], [s.fileno()])
        s.close()
    except OSError as exc:
        ctl.sendall(b"er" + str(exc).encode()[:200].ljust(200))
"""

_START_TIMEOUT_SECONDS: Final = 10
_HOLDER_DEVICES: Final[tuple[str, ...]] = ("/dev/null", "/dev/random", "/dev/urandom")


class NamespaceHolder:
    """Owns the user and network namespace that a bwrap sandbox's commands share."""

    def __init__(self, bwrap_path: str) -> None:
        self._bwrap_path = bwrap_path
        self._process: subprocess.Popen[bytes] | None = None
        self._ctl: socket.socket | None = None
        self._pid: int | None = None
        self._lock = threading.Lock()

    @property
    def pid(self) -> int:
        """Host PID of the holder; ``nsenter --target`` joins its namespaces."""
        if self._pid is None:
            msg = "Namespace holder is not running"
            raise RuntimeError(msg)
        return self._pid

    @property
    def running(self) -> bool:
        """Whether the holder process is alive."""
        return self._process is not None and self._process.poll() is None

    def nsenter_prefix(self, nsenter_path: str) -> list[str]:
        """Argv prefix that runs the rest of a command inside the namespaces."""
        return [
            nsenter_path,
            f"--target={self.pid}",
            "--user",
            "--net",
            "--preserve-credentials",
            "--",
        ]

    def _argv(self, control_fd: int) -> list[str]:
        """The holder's argv; it serves requests on *control_fd*."""
        return holder_argv(
            self._bwrap_path,
            [sys.executable, "-I", "-c", _HOLDER_SCRIPT, str(control_fd)],
        )

    async def start(self) -> None:
        """Start the holder and wait until it reports its PID."""
        await asyncio.to_thread(self._start_blocking)

    def _start_blocking(self) -> None:
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        argv = self._argv(child.fileno())
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed argv, trusted script
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env={},
                pass_fds=(child.fileno(),),
            )
        except OSError as exc:
            parent.close()
            child.close()
            msg = f"Could not start the sandbox network namespace: {exc}"
            raise SandboxStartupError(msg) from exc
        child.close()
        parent.settimeout(_START_TIMEOUT_SECONDS)
        try:
            raw = parent.recv(4)
        except OSError:
            raw = b""
        if len(raw) != 4:
            process.kill()
            _, err = process.communicate()
            parent.close()
            detail = (err or b"").decode("utf-8", "replace").strip()
            msg = f"Could not start the sandbox network namespace: {detail or 'no response'}"
            raise SandboxStartupError(msg)
        parent.settimeout(None)
        self._process = process
        self._ctl = parent
        self._pid = int.from_bytes(raw, "little", signed=True)

    def _request(self, op: bytes, port: int = 0) -> socket.socket:
        with self._lock:
            if self._ctl is None or not self.running:
                msg = "The sandbox network namespace is not running"
                raise ConnectionError(msg)
            self._ctl.sendall(op + port.to_bytes(4, "little"))
            data, fds, _flags, _addr = socket.recv_fds(self._ctl, 202, 1)
        if data[:2] == b"ok" and fds:
            return socket.socket(fileno=fds[0])
        for fd in fds:
            os.close(fd)
        reason = data[2:].decode("utf-8", "replace").strip() or "no answer"
        raise ConnectionError(reason)

    async def listen(self) -> socket.socket:
        """Return a socket listening on the namespace's ``127.0.0.1``."""
        sock = await asyncio.to_thread(self._request, b"LIST")
        sock.setblocking(False)
        return sock

    async def connect(self, port: int) -> socket.socket:
        """Return a socket connected to *port* inside the namespace."""
        sock = await asyncio.to_thread(self._request, b"CONN", port)
        sock.setblocking(False)
        return sock

    async def stop(self) -> None:
        """Stop the holder; the namespace disappears with its last process."""
        ctl, self._ctl = self._ctl, None
        process, self._process = self._process, None
        self._pid = None
        if ctl is not None:
            with contextlib.suppress(OSError):
                ctl.close()
        if process is not None and process.poll() is None:
            process.kill()
            with contextlib.suppress(Exception):
                await asyncio.to_thread(process.wait, 5)


def holder_argv(bwrap_path: str, command: list[str]) -> list[str]:
    """bwrap argv that runs *command* as the namespace holder.

    No ``--dev`` here: with it, bwrap leaves the network namespace owned by a
    namespace nsenter cannot join as an unprivileged user. The read-only ``/``
    bind cannot open device nodes, so the few devices Python needs are bound
    one by one. Without ``/dev/urandom``, Python aborts at start-up wherever
    ``getrandom`` is not ready yet, as on some WSL2 kernels.
    """
    argv = [
        bwrap_path,
        "--unshare-user",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--ro-bind",
        "/",
        "/",
    ]
    for device in _HOLDER_DEVICES:
        if os.path.exists(device):
            argv.extend(["--dev-bind", device, device])
    return [*argv, "--", *command]


def nsenter_path() -> str | None:
    """Path of ``nsenter`` (util-linux), which joins the holder's namespaces."""
    return find_program("nsenter")
