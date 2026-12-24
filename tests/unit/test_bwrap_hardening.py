"""Unit tests for the bwrap seccomp filter and resource limits (#476)."""

from __future__ import annotations

import struct

import pytest

from agent_forge.sandbox import limits, seccomp


def _decode(program: bytes) -> list[tuple[int, int, int, int]]:
    return [struct.unpack("<HBBI", program[i : i + 8]) for i in range(0, len(program), 8)]


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_filter_checks_the_architecture_first(arch: str) -> None:
    prog = _decode(seccomp.build_filter(arch))
    assert prog[0] == (0x20, 0, 0, 4)  # load seccomp_data.arch
    assert prog[1][0] == 0x15  # compare with the expected arch id
    assert prog[-2][3] == 0x00050000 | 1  # EPERM
    assert prog[-1][3] == 0x00050000 | 38  # ENOSYS for clone3


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_filter_denies_every_listed_call(arch: str) -> None:
    prog = _decode(seccomp.build_filter(arch))
    compared = {k for code, _jt, _jf, k in prog if code == 0x15}
    table = seccomp._TABLES[arch]
    for name in seccomp.DENIED_SYSCALLS:
        assert table[name] in compared, name
    assert {table["clone"], table["unshare"], table["clone3"]} <= compared


def test_filter_jumps_stay_inside_the_program() -> None:
    prog = _decode(seccomp.build_filter("x86_64"))
    for index, (code, jt, jf, _k) in enumerate(prog):
        if code != 0x06:  # every non-return instruction falls or jumps to a later one
            assert index + 1 + max(jt, jf) < len(prog)
    assert prog[-1][0] == 0x06


def test_unknown_architecture_is_refused() -> None:
    with pytest.raises(ValueError, match="No seccomp filter"):
        seccomp.build_filter("riscv64")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("512m", 512 * 1024**2), ("2g", 2 * 1024**3), ("1.5G", int(1.5 * 1024**3)), ("1024", 1024)],
)
def test_parse_memory(value: str, expected: int) -> None:
    assert limits.parse_memory(value) == expected


def test_parse_memory_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="Invalid memory limit"):
        limits.parse_memory("lots")


def test_limits_use_a_cgroup_scope_when_systemd_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "_systemd_scope_works", lambda: True)
    monkeypatch.setattr(limits, "_systemd_run_expands_environment", lambda: False)
    monkeypatch.setattr(limits.shutil, "which", lambda _name: "/usr/bin/systemd-run")
    prefix = limits.limit_prefix(cpu_limit=1.5, memory_limit="512m")
    assert prefix[:3] == ["/usr/bin/systemd-run", "--user", "--scope"]
    assert f"MemoryMax={512 * 1024**2}" in prefix
    assert f"TasksMax={limits.PIDS_LIMIT}" in prefix
    assert "CPUQuota=150%" in prefix
    assert limits.limit_plan().memory


def test_the_scope_never_rewrites_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """systemd 258+ would turn ``$$`` into ``$`` and expand ``${NAME}`` (#947)."""
    monkeypatch.setattr(limits, "_systemd_scope_works", lambda: True)
    monkeypatch.setattr(limits, "_systemd_run_expands_environment", lambda: True)
    monkeypatch.setattr(limits.shutil, "which", lambda _name: "/usr/bin/systemd-run")
    prefix = limits.limit_prefix(cpu_limit=1.0, memory_limit="512m")
    assert "--expand-environment=no" in prefix
    assert prefix.index("--expand-environment=no") < prefix.index("--")


@pytest.mark.parametrize(
    ("help_text", "expected"),
    [("  --expand-environment=BOOL  Control expansion\n", True), ("  --scope\n", False)],
)
def test_expansion_option_is_detected_from_help(
    monkeypatch: pytest.MonkeyPatch, help_text: str, expected: bool
) -> None:
    import subprocess

    limits._systemd_run_expands_environment.cache_clear()
    monkeypatch.setattr(limits.shutil, "which", lambda _name: "/usr/bin/systemd-run")
    monkeypatch.setattr(
        limits.subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, stdout=help_text, stderr=""),
    )
    try:
        assert limits._systemd_run_expands_environment() is expected
    finally:
        limits._systemd_run_expands_environment.cache_clear()


def test_expansion_probe_without_systemd_run(monkeypatch: pytest.MonkeyPatch) -> None:
    limits._systemd_run_expands_environment.cache_clear()
    monkeypatch.setattr(limits.shutil, "which", lambda _name: None)
    try:
        assert limits._systemd_run_expands_environment() is False
    finally:
        limits._systemd_run_expands_environment.cache_clear()


def test_limits_fall_back_to_rlimits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "_systemd_scope_works", lambda: False)
    monkeypatch.setattr(limits.shutil, "which", lambda _name: "/usr/bin/prlimit")
    monkeypatch.setattr(limits.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(limits, "_user_process_count", lambda: 40)
    prefix = limits.limit_prefix(cpu_limit=1.0, memory_limit="512m")
    assert prefix == [
        "/usr/bin/prlimit",
        "--core=0",
        f"--data={512 * 1024**2}",
        f"--nproc={40 + limits.PIDS_LIMIT}",
        "--",
    ]
    plan = limits.limit_plan()
    assert plan.method == "rlimit"
    assert "CPU not limited" in plan.describe()


def test_launch_env_carries_only_the_bus_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "_systemd_scope_works", lambda: True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    assert limits.launch_env() == {"XDG_RUNTIME_DIR": "/run/user/1000"} | (
        {"DBUS_SESSION_BUS_ADDRESS": limits.os.environ["DBUS_SESSION_BUS_ADDRESS"]}
        if limits.os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        else {}
    )
    monkeypatch.setattr(limits, "_systemd_scope_works", lambda: False)
    assert limits.launch_env() == {}
