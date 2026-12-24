"""Reach servers running inside a sandbox: find listening ports and open byte streams.

The Studio bridge uses this to forward a sandbox port to the user's browser,
even when the sandbox has no network (#335).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import struct
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

_TCP_LISTEN_STATE = "0A"

# Relay run inside the sandbox: stdin -> 127.0.0.1:<port> -> stdout.
_PY_RELAY = r"""
import os, socket, sys, threading
port = int(sys.argv[1])
try:
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
except OSError:
    s = socket.create_connection(("::1", port), timeout=5)
s.settimeout(None)
def upstream():
    while True:
        data = os.read(0, 65536)
        if not data:
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            return
        s.sendall(data)
threading.Thread(target=upstream, daemon=True).start()
while True:
    data = s.recv(65536)
    if not data:
        break
    view = memoryview(data)
    while view:
        view = view[os.write(1, view):]
"""

RELAY_SCRIPT = (
    'if command -v python3 >/dev/null 2>&1; then exec python3 -c "$AF_RELAY" "$AF_PORT"; '
    "elif command -v bash >/dev/null 2>&1; then exec bash -c "
    "'exec 3<>/dev/tcp/127.0.0.1/$AF_PORT || exit 111; cat <&3 & cat >&3; wait'; "
    'else echo "no python3 or bash in the sandbox to relay the port" >&2; exit 127; fi'
)
"""Shell script that relays stdin/stdout to ``$AF_PORT``; ``$AF_RELAY`` holds the Python relay."""


def relay_env(port: int) -> dict[str, str]:
    """Environment for :data:`RELAY_SCRIPT` targeting *port*."""
    return {"AF_PORT": str(port), "AF_RELAY": _PY_RELAY}


def parse_listening_ports(proc_net_tcp: str, inodes: set[str] | None = None) -> set[int]:
    """Return TCP ports in LISTEN state from ``/proc/net/tcp`` or ``tcp6`` text.

    With *inodes*, keep only sockets whose inode is in that set.
    """
    ports: set[int] = set()
    for line in proc_net_tcp.splitlines():
        fields = line.split()
        if len(fields) < 10 or fields[3] != _TCP_LISTEN_STATE or ":" not in fields[1]:
            continue
        if inodes is not None and fields[9] not in inodes:
            continue
        with contextlib.suppress(ValueError):
            ports.add(int(fields[1].rsplit(":", 1)[1], 16))
    return ports


def _children_of(proc_root: Path) -> dict[int, list[int]]:
    children: dict[int, list[int]] = {}
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Fields after the ")" that closes the command name: state, ppid, ...
        rest = stat.rsplit(")", 1)[-1].split()
        if len(rest) >= 2 and rest[1].isdigit():
            children.setdefault(int(rest[1]), []).append(int(entry.name))
    return children


def descendants(pid: int, proc_root: str = "/proc") -> list[int]:
    """Every process below *pid* now, through the host's ``/proc``."""
    children = _children_of(Path(proc_root))
    found: list[int] = []
    queue = list(children.get(pid, []))
    while queue:
        child = queue.pop()
        found.append(child)
        queue.extend(children.get(child, []))
    return found


def host_listening_ports(root_pids: list[int], proc_root: str = "/proc") -> set[int]:
    """Ports that *root_pids* or their descendants listen on, read from the host ``/proc``."""
    root = Path(proc_root)
    if not root_pids or not root.is_dir():
        return set()
    children = _children_of(root)
    pending = list(root_pids)
    seen: set[int] = set()
    inodes: set[str] = set()
    net_tables: list[str] = []
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        pending.extend(children.get(pid, []))
        fd_dir = root / str(pid) / "fd"
        with contextlib.suppress(OSError):
            for fd in fd_dir.iterdir():
                with contextlib.suppress(OSError):
                    target = os.readlink(fd)
                    if target.startswith("socket:["):
                        inodes.add(target[8:-1])
        if not net_tables:
            for name in ("tcp", "tcp6"):
                with contextlib.suppress(OSError):
                    net_tables.append((root / str(pid) / "net" / name).read_text(encoding="utf-8"))
    if not inodes:
        return set()
    ports: set[int] = set()
    for table in net_tables:
        ports |= parse_listening_ports(table, inodes)
    return ports


STOP_LISTENER_SCRIPT = """
import os, signal, sys, time
hexport = "%04X" % int(sys.argv[1])
inodes = set()
for table in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        lines = open(table).read().splitlines()[1:]
    except OSError:
        continue
    for line in lines:
        f = line.split()
        if len(f) > 9 and f[3] == "0A" and f[1].rsplit(":", 1)[1] == hexport:
            inodes.add(f[9])
pids = set()
for name in os.listdir("/proc"):
    if not name.isdigit() or int(name) == os.getpid():
        continue
    try:
        fds = os.listdir("/proc/%s/fd" % name)
    except OSError:
        continue
    for fd in fds:
        try:
            link = os.readlink("/proc/%s/fd/%s" % (name, fd))
        except OSError:
            continue
        if link.startswith("socket:[") and link[8:-1] in inodes:
            pids.add(int(name))
            break
def alive(pid):
    try:
        return open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False
for pid in pids:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
for _ in range(30):
    if not any(alive(p) for p in pids):
        break
    time.sleep(0.1)
for pid in pids:
    if alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
print(len(pids))
"""
"""Python run inside a sandbox to stop the processes listening on ``argv[1]``."""


class PortStream(ABC):
    """A byte stream to one TCP connection inside a sandbox."""

    @abstractmethod
    async def read(self) -> bytes:
        """Return the next chunk, or ``b""`` at end of stream."""

    @abstractmethod
    async def write(self, data: bytes) -> None:
        """Send *data* to the sandbox server."""

    @abstractmethod
    async def close_write(self) -> None:
        """Signal end of request data; the server can still answer."""

    @abstractmethod
    async def close(self) -> None:
        """Close the stream in both directions."""


class TcpPortStream(PortStream):
    """A plain TCP connection, for sandboxes that share the host network."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer

    @classmethod
    async def connect(cls, port: int, host: str = "127.0.0.1") -> TcpPortStream:
        """Open a connection to *host*:*port*."""
        reader, writer = await asyncio.open_connection(host, port)
        return cls(reader, writer)

    async def read(self) -> bytes:
        return await self._reader.read(65536)

    async def write(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def close_write(self) -> None:
        if self._writer.can_write_eof():
            with contextlib.suppress(OSError):
                self._writer.write_eof()

    async def close(self) -> None:
        self._writer.close()
        with contextlib.suppress(OSError, ConnectionError):
            await self._writer.wait_closed()


class DockerExecPortStream(PortStream):
    """A relay process started with ``docker exec``; its stdout arrives in 8-byte frames."""

    def __init__(self, raw_sock: socket.socket, keepalive: Any = None) -> None:
        self._sock = raw_sock
        self._keepalive = keepalive  # docker-py response object owning the socket
        self._sock.setblocking(False)
        self._buffer = bytearray()
        self._eof = False

    async def _recv_more(self) -> bool:
        loop = asyncio.get_running_loop()
        try:
            chunk = await loop.sock_recv(self._sock, 65536)
        except OSError:
            chunk = b""
        if not chunk:
            self._eof = True
            return False
        self._buffer.extend(chunk)
        return True

    async def read(self) -> bytes:
        while True:
            if len(self._buffer) >= 8:
                stream_type, size = struct.unpack(">BxxxI", bytes(self._buffer[:8]))
                if len(self._buffer) >= 8 + size:
                    payload = bytes(self._buffer[8 : 8 + size])
                    del self._buffer[: 8 + size]
                    if stream_type == 1 and payload:
                        return payload
                    continue
            if self._eof or not await self._recv_more():
                return b""

    async def write(self, data: bytes) -> None:
        await asyncio.get_running_loop().sock_sendall(self._sock, data)

    async def close_write(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_WR)

    async def close(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.close()
        if self._keepalive is not None:
            with contextlib.suppress(Exception):
                self._keepalive.close()


async def pump(source: PortStream | asyncio.StreamReader, sink: Any) -> None:
    """Copy *source* to *sink* until end of stream, then half-close *sink*."""
    while True:
        data = (
            await source.read(65536)
            if isinstance(source, asyncio.StreamReader)
            else await source.read()
        )
        if not data:
            break
        if isinstance(sink, PortStream):
            await sink.write(data)
        else:
            sink.write(data)
            await sink.drain()
    if isinstance(sink, PortStream):
        await sink.close_write()
    elif sink.can_write_eof():
        with contextlib.suppress(OSError):
            sink.write_eof()
