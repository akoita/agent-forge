"""The bubblewrap network-namespace holder: argv, start-up and its socket protocol (#586).

The holder script runs for real here, but without bwrap (``holder_argv`` is
replaced by the bare command), so the control-socket protocol is tested on any
Linux machine. The integration suite runs it inside real namespaces.
"""

from __future__ import annotations

import asyncio
import socket
import sys
from typing import TYPE_CHECKING

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import bwrap_netns
from agent_forge.sandbox.bwrap_netns import NamespaceHolder, holder_argv, nsenter_path

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="bubblewrap namespaces are Linux-only"
)


# ── holder_argv ─────────────────────────────────────────────────────────


def test_holder_argv_isolates_and_binds_only_needed_devices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bwrap_netns.os.path, "exists", lambda p: p != "/dev/random")
    argv = holder_argv("/usr/bin/bwrap", ["python", "-c", "x"])
    assert argv[0] == "/usr/bin/bwrap"
    for flag in ("--unshare-user", "--unshare-net", "--die-with-parent", "--new-session"):
        assert flag in argv
    assert "--dev" not in argv  # see holder_argv's docstring
    assert argv[argv.index("--ro-bind") + 1 : argv.index("--ro-bind") + 3] == ["/", "/"]
    binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--dev-bind"]
    assert binds == ["/dev/null", "/dev/urandom"]
    assert argv[-4:] == ["--", "python", "-c", "x"]


def test_nsenter_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bwrap_netns.shutil, "which", lambda name: f"/bin/{name}")
    assert nsenter_path() == "/bin/nsenter"


# ── Lifecycle without bwrap ─────────────────────────────────────────────


@pytest.fixture
def no_bwrap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the holder command directly instead of under bwrap."""
    monkeypatch.setattr(bwrap_netns, "holder_argv", lambda _bwrap, command: command)


@pytest.fixture
async def holder(no_bwrap: None) -> AsyncIterator[NamespaceHolder]:
    h = NamespaceHolder("/unused/bwrap")
    await h.start()
    try:
        yield h
    finally:
        await h.stop()


def test_not_started() -> None:
    h = NamespaceHolder("/usr/bin/bwrap")
    assert h.running is False
    with pytest.raises(RuntimeError, match="not running"):
        _ = h.pid
    with pytest.raises(RuntimeError, match="not running"):
        h.nsenter_prefix("/usr/bin/nsenter")


async def test_request_before_start_fails() -> None:
    with pytest.raises(ConnectionError, match="not running"):
        await NamespaceHolder("/usr/bin/bwrap").listen()


async def test_start_reports_pid_and_nsenter_prefix(holder: NamespaceHolder) -> None:
    assert holder.running is True
    assert holder.pid > 0
    assert holder.nsenter_prefix("/bin/nsenter") == [
        "/bin/nsenter",
        f"--target={holder.pid}",
        "--user",
        "--net",
        "--preserve-credentials",
        "--",
    ]


async def test_listen_then_connect_round_trip(holder: NamespaceHolder) -> None:
    listener = await holder.listen()
    port = listener.getsockname()[1]
    assert listener.getsockname()[0] == "127.0.0.1"
    client = await holder.connect(port)
    loop = asyncio.get_running_loop()
    server, _ = await loop.sock_accept(listener)
    try:
        await loop.sock_sendall(client, b"ping")
        assert await loop.sock_recv(server, 4) == b"ping"
    finally:
        for s in (server, client, listener):
            s.close()


async def test_connect_to_a_closed_port_is_a_connection_error(holder: NamespaceHolder) -> None:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(ConnectionError):
        await holder.connect(port)
    # The holder keeps serving after a failed request.
    (await holder.listen()).close()


async def test_stop_ends_the_holder(no_bwrap: None) -> None:
    h = NamespaceHolder("/unused/bwrap")
    await h.start()
    process = h._process
    assert process is not None
    await h.stop()
    assert process.poll() is not None
    assert h.running is False
    with pytest.raises(ConnectionError):
        await h.listen()
    await h.stop()  # idempotent


async def test_missing_bwrap_is_a_startup_error() -> None:
    with pytest.raises(SandboxStartupError, match="Could not start the sandbox network namespace"):
        await NamespaceHolder("/nonexistent/bwrap").start()


async def test_holder_that_dies_at_once_reports_its_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bwrap_netns,
        "holder_argv",
        lambda _b, _c: [sys.executable, "-c", "import sys; sys.exit('bwrap: no userns')"],
    )
    with pytest.raises(SandboxStartupError, match="bwrap: no userns"):
        await NamespaceHolder("/unused").start()


async def test_silent_holder_reports_no_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bwrap_netns, "holder_argv", lambda _b, _c: [sys.executable, "-c", "0"])
    with pytest.raises(SandboxStartupError, match="no response"):
        await NamespaceHolder("/unused").start()
