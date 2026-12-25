"""LaunchSpec renders the same decisions for bwrap and forge-sandbox (RFC-016)."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.launch_spec import LaunchSpec, Mount, to_bwrap_argv, to_json
from agent_forge.sandbox.mount_check import requested_mounts

if TYPE_CHECKING:
    from pathlib import Path


def _spec(**overrides: object) -> LaunchSpec:
    fields: dict[str, object] = {
        "argv": ("/bin/sh", "-c", "true"),
        "chdir": "/workspace",
        "env": {"PATH": "/usr/bin", "HOME": "/tmp/home"},
        "mounts": (
            Mount("proc", "/proc"),
            Mount("tmpfs", "/tmp"),
            Mount("ro_bind", "/usr", "/usr"),
            Mount("bind", "/workspace", "/repo"),
        ),
        "namespace_holder_pid": 42,
    }
    fields.update(overrides)
    return LaunchSpec(**fields)  # type: ignore[arg-type]


def test_bwrap_argv_keeps_the_historical_order() -> None:
    argv = to_bwrap_argv(_spec(), bwrap_path="/b", seccomp_fd=9, nsenter_path="/n")
    assert argv == [
        "/n", "--target=42", "--user", "--net", "--preserve-credentials", "--",
        "/b", "--unshare-user", "--disable-userns", "--unshare-pid", "--unshare-ipc",
        "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL", "--clearenv",
        "--die-with-parent", "--new-session",
        "--proc", "/proc", "--tmpfs", "/tmp", "--ro-bind", "/usr", "/usr",
        "--bind", "/repo", "/workspace",
        "--remount-ro", "/", "--chdir", "/workspace",
        "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp/home",
        "--seccomp", "9", "--", "/bin/sh", "-c", "true",
    ]  # fmt: skip


def test_bwrap_argv_without_a_holder_or_options() -> None:
    spec = _spec(
        namespace_holder_pid=None,
        unshare=("user", "net"),
        disable_nested_userns=False,
        remount_root_ro=False,
        die_with_parent=False,
        new_session=False,
    )
    argv = to_bwrap_argv(spec, bwrap_path="/b", seccomp_fd=3)
    assert argv[:4] == ["/b", "--unshare-user", "--unshare-net", "--cap-drop"]
    assert "--remount-ro" not in argv
    assert "--die-with-parent" not in argv


def test_a_read_only_tmpfs_is_a_tmpfs_remounted_read_only() -> None:
    spec = _spec(mounts=(Mount("ro_bind", "/usr", "/usr"), Mount("ro_tmpfs", "/usr/secret")))
    argv = to_bwrap_argv(spec, bwrap_path="/b", seccomp_fd=9, nsenter_path="/n")
    start = argv.index("--ro-bind")
    assert argv[start : start + 8] == [
        "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/secret", "--remount-ro", "/usr/secret",
        "--remount-ro",
    ]  # fmt: skip
    assert json.loads(to_json(spec))["mounts"][1] == {"kind": "ro_tmpfs", "dest": "/usr/secret"}


def test_extra_options_come_last_before_the_seccomp_filter() -> None:
    argv = to_bwrap_argv(
        _spec(), bwrap_path="/b", seccomp_fd=9, nsenter_path="/n", extra_options=["--info-fd", "5"]
    )
    end = argv.index("--seccomp")
    assert argv[end - 2 : end + 3] == ["--info-fd", "5", "--seccomp", "9", "--"]
    assert argv[end - 5] == "--setenv"


async def test_the_default_sandbox_keeps_its_mount_check_and_hides_private_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.sandbox import bwrap
    from agent_forge.sandbox.base import SandboxConfig

    repo = tmp_path / "repo"
    repo.mkdir()
    secret_file = tmp_path / "tools" / "token"
    secret_dir = tmp_path / "tools" / "keys"
    secret_dir.mkdir(parents=True)
    secret_file.write_text("x", encoding="utf-8")
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: tmp_path / "home"))
    monkeypatch.setattr(bwrap, "private_files_in", lambda _dirs: [secret_dir, secret_file])
    monkeypatch.setattr("agent_forge.sandbox.bwrap.platform.system", lambda: "Linux")
    monkeypatch.setattr("agent_forge.sandbox.bwrap.shutil.which", lambda _name: "/usr/bin/bwrap")
    sandbox = bwrap.BwrapSandbox()
    await sandbox.start(str(repo), SandboxConfig(backend="bwrap", network_mode="off"))

    spec = sandbox._launch_spec("true")
    assert Mount("ro_tmpfs", str(secret_dir)) in spec.mounts
    empty = sandbox._empty_file
    assert empty is not None
    assert Mount("ro_bind", str(secret_file), empty) in spec.mounts

    launch = sandbox._prepare_launch("true")
    try:
        gate = launch.gate
        assert gate is not None
        argv = launch.argv
        assert argv[argv.index("--seccomp") - 4 : argv.index("--seccomp")] == gate.bwrap_options()
        assert launch.pass_fds == (*launch.fds, *gate.child_fds)
        at = argv.index(str(secret_dir))
        assert argv[at - 1 : at + 3] == [
            "--tmpfs",
            str(secret_dir),
            "--remount-ro",
            str(secret_dir),
        ]
        at = argv.index(empty)
        assert argv[at - 1 : at + 2] == ["--ro-bind", empty, str(secret_file)]
        # The check reads its mounts from this argv, so it must understand all of it.
        requested = requested_mounts(argv, "/usr/bin/bwrap")
        assert (empty, str(secret_file)) in requested.binds
    finally:
        for fd in launch.fds:
            os.close(fd)
        launch.abandon()
        await sandbox.stop()


def test_joining_a_holder_needs_nsenter() -> None:
    with pytest.raises(ValueError, match="nsenter"):
        to_bwrap_argv(_spec(), bwrap_path="/b", seccomp_fd=3)


def test_json_carries_every_decision() -> None:
    doc = json.loads(to_json(_spec()))
    assert doc["version"] == 1
    assert doc["namespace_holder_pid"] == 42
    assert doc["mounts"][0] == {"kind": "proc", "dest": "/proc"}
    assert doc["mounts"][3] == {"kind": "bind", "dest": "/workspace", "source": "/repo"}
    assert doc["env"] == {"PATH": "/usr/bin", "HOME": "/tmp/home"}
    assert doc["argv"] == ["/bin/sh", "-c", "true"]
    assert doc["drop_capabilities"] is True


@pytest.mark.parametrize(
    ("kind", "dest", "source", "message"),
    [
        ("loop", "/x", None, "Unknown mount kind"),
        ("bind", "/x", None, "needs source"),
        ("tmpfs", "/x", "/y", "takes no source"),
        ("tmpfs", "x", None, "absolute"),
        ("ro_bind", "/x", "y", "absolute"),
    ],
)
def test_invalid_mounts_are_refused(kind: str, dest: str, source: str | None, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Mount(kind, dest, source)  # type: ignore[arg-type]


def test_invalid_specs_are_refused() -> None:
    with pytest.raises(ValueError, match="command"):
        _spec(argv=())
    with pytest.raises(ValueError, match="Unknown namespaces"):
        _spec(unshare=("user", "time"))


def test_a_source_identity_reaches_only_the_json_document() -> None:
    plain = LaunchSpec(
        argv=("/bin/true",), chdir="/w", env={}, mounts=(Mount("bind", "/w", "/srv/w"),)
    )
    named = LaunchSpec(
        argv=("/bin/true",),
        chdir="/w",
        env={},
        mounts=(Mount("bind", "/w", "/srv/w", source_id=(64, 1234)),),
    )
    assert to_bwrap_argv(named, bwrap_path="/usr/bin/bwrap", seccomp_fd=9) == to_bwrap_argv(
        plain, bwrap_path="/usr/bin/bwrap", seccomp_fd=9
    )
    assert json.loads(to_json(named))["mounts"] == [
        {"kind": "bind", "dest": "/w", "source": "/srv/w", "source_id": [64, 1234]}
    ]
    assert "source_id" not in json.loads(to_json(plain))["mounts"][0]
