"""Sandbox containers of a dead agent-forge process are stopped (#464)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from agent_forge.sandbox import orphans
from agent_forge.sandbox.orphans import (
    OWNER_LABEL,
    owner_is_gone,
    owner_label,
    reap_orphaned_sandboxes,
    reap_orphaned_sandboxes_once,
)

if TYPE_CHECKING:
    import pytest


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _container(owner: str) -> MagicMock:
    container = MagicMock()
    container.labels = {OWNER_LABEL: owner}
    container.short_id = owner[-6:]
    return container


def test_owner_label_names_this_process() -> None:
    assert owner_label() == f"{socket.gethostname()}:{os.getpid()}"


def test_only_a_dead_process_on_this_host_counts_as_gone() -> None:
    host = socket.gethostname()
    assert owner_is_gone(f"{host}:{_dead_pid()}")
    assert not owner_is_gone(owner_label())
    assert not owner_is_gone(f"{host}:1")  # alive (init), or not ours to signal
    assert not owner_is_gone(f"another-host:{_dead_pid()}")
    assert not owner_is_gone("garbage")


def test_reap_stops_orphans_and_keeps_live_owners() -> None:
    host = socket.gethostname()
    orphan = _container(f"{host}:{_dead_pid()}")
    mine = _container(owner_label())
    remote = _container(f"another-host:{_dead_pid()}")
    client = MagicMock()
    client.containers.list.return_value = [orphan, mine, remote]

    assert reap_orphaned_sandboxes(client) == 1

    client.containers.list.assert_called_once_with(filters={"label": OWNER_LABEL})
    orphan.stop.assert_called_once_with(timeout=2)
    mine.stop.assert_not_called()
    remote.stop.assert_not_called()


def test_reap_runs_once_per_process_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orphans, "_reaped", False)
    client = MagicMock()
    client.containers.list.side_effect = RuntimeError("docker down")
    assert reap_orphaned_sandboxes_once(client) == 0
    assert reap_orphaned_sandboxes_once(client) == 0
    assert client.containers.list.call_count == 1
