"""Memory watchdog for the macOS sandbox (#499), with a fake sampler."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.memory_watchdog import MemoryTrip, process_tree, watch_memory
from agent_forge.sandbox.seatbelt import SeatbeltSandbox

if TYPE_CHECKING:
    from pathlib import Path

MIB = 1024 * 1024


class FakeSampler:
    """Reports a fixed footprint for each pid it was told about."""

    def __init__(self, tree: dict[int, list[int]], sizes: dict[int, int]) -> None:
        self.tree = tree
        self.sizes = sizes

    def children(self, pid: int) -> list[int]:
        return self.tree.get(pid, [])

    def group_members(self, pgid: int) -> list[int]:
        return []

    def footprint(self, pid: int) -> int:
        return self.sizes.get(pid, 0)


class RealTreeSampler(FakeSampler):
    """Every live pid weighs *size*; children come from the fake tree."""

    def __init__(self, size: int) -> None:
        super().__init__({}, {})
        self.size = size

    def footprint(self, pid: int) -> int:
        return self.size


def test_process_tree_walks_children_and_skips_cycles() -> None:
    sampler = FakeSampler({1: [2, 3], 2: [4], 4: [1]}, {})
    assert process_tree(sampler, 1) == [1, 2, 3, 4]


async def test_watchdog_kills_a_tree_over_the_limit() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    try:
        trip = await asyncio.wait_for(
            watch_memory(proc.pid, 256 * MIB, RealTreeSampler(300 * MIB), interval=0.01),
            timeout=5,
        )
        assert proc.wait(timeout=5) == -9
        assert trip == MemoryTrip(used_bytes=300 * MIB, limit_bytes=256 * MIB)
        assert "300 MiB" in trip.message()
        assert "256 MiB limit" in trip.message()
    finally:
        if proc.poll() is None:
            proc.kill()


async def test_watchdog_sums_the_tree_and_keeps_watching_under_the_limit() -> None:
    sampler = FakeSampler({10: [11]}, {10: 100 * MIB, 11: 100 * MIB})
    task = asyncio.create_task(watch_memory(10, 256 * MIB, sampler, interval=0.01))
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def _linux_seatbelt(tmp_path: Path, sampler: FakeSampler, limit_mib: int) -> SeatbeltSandbox:
    """A SeatbeltSandbox whose commands run in plain bash, to test the wiring off macOS."""
    sb = SeatbeltSandbox(sampler=sampler)
    sb._repo_path = str(tmp_path)
    sb._temp_dir = str(tmp_path)
    sb._memory_limit = limit_mib * MIB
    sb._argv = lambda command: ["/bin/bash", "-c", command]  # type: ignore[method-assign]
    return sb


async def test_command_over_the_limit_exits_137_with_a_reason(tmp_path: Path) -> None:
    sb = _linux_seatbelt(tmp_path, RealTreeSampler(600 * MIB), 512)
    result = await sb._run_command("echo started; sleep 30", timeout_seconds=10)
    assert result.exit_code == 137
    assert "600 MiB of memory, over the sandbox's 512 MiB limit" in result.stderr


async def test_command_under_the_limit_is_untouched(tmp_path: Path) -> None:
    sb = _linux_seatbelt(tmp_path, RealTreeSampler(10 * MIB), 512)
    result = await sb._run_command("echo hi; exit 3", timeout_seconds=10)
    assert result.exit_code == 3
    assert result.stdout == "hi\n"
    assert result.stderr == ""


def test_describe_says_whether_memory_is_capped() -> None:
    assert "memory capped" in SeatbeltSandbox(sampler=RealTreeSampler(0)).describe()["limits"]


async def test_invalid_memory_limit_is_refused(tmp_path: Path) -> None:
    from agent_forge.llm.errors import SandboxStartupError

    with pytest.raises(SandboxStartupError, match="Invalid memory limit"):
        SeatbeltSandbox._validate(SandboxConfig(backend="seatbelt", memory_limit="lots"))
