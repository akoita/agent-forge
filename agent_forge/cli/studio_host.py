"""Run Studio under a host program, such as the desktop app, that owns its lifetime.

The host starts ``agent-forge studio --ready-json``, reads one JSON line from
stdout, and keeps stdin open. Studio stops when stdin closes, so it never
outlives its host, even when the host crashes or runs across the WSL boundary,
where killing ``wsl.exe`` does not end the Linux process (ADR-057).
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from typing import TYPE_CHECKING, Protocol

import click

if TYPE_CHECKING:
    from fastapi import FastAPI

READY_EVENT = "agent-forge-studio-ready"
_SHUTDOWN_GRACE_SECONDS = 5


class _Stoppable(Protocol):
    should_exit: bool


def bind_studio_socket(host: str, port: int) -> socket.socket:
    """Bind and listen on ``host:port``; port 0 picks a free one.

    Listening before the ready line is printed means the host's first request
    waits for the app to start instead of being refused.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
    except OSError as exc:
        sock.close()
        msg = f"Studio cannot listen on {host}:{port}: {exc.strerror or exc}"
        raise click.ClickException(msg) from exc
    return sock


def ready_line(url: str, bearer_token: str) -> str:
    """Return the line that tells the host where Studio is and how to sign in."""
    return json.dumps(
        {"event": READY_EVENT, "url": url, "connect_url": f"{url}/#token={bearer_token}"}
    )


def stop_when_closed(server: _Stoppable, fd: int) -> threading.Thread:
    """Ask *server* to exit once the file descriptor *fd* reaches its end."""

    def _wait() -> None:
        while os.read(fd, 4096):
            pass
        server.should_exit = True

    thread = threading.Thread(target=_wait, name="studio-host-watch", daemon=True)
    thread.start()
    return thread


def serve_for_host(app: FastAPI, sock: socket.socket, *, url: str, bearer_token: str) -> None:
    """Print the ready line, then serve *app* until the host closes stdin."""
    import uvicorn

    server = uvicorn.Server(
        # stdout carries the ready line, so requests are not logged there.
        uvicorn.Config(app, access_log=False, timeout_graceful_shutdown=_SHUTDOWN_GRACE_SECONDS)
    )
    # The descriptor, not sys.stdin: a thread blocked in the buffered reader holds
    # its lock and aborts the interpreter at exit.
    stop_when_closed(server, sys.stdin.fileno())
    sys.stdout.write(ready_line(url, bearer_token) + "\n")
    sys.stdout.flush()
    server.run(sockets=[sock])
