"""Pinned toolchains install on the universal image through a controlled setup step (#478).

Needs Docker, the ``agent-forge-sandbox:universal`` image and internet access.
The ``Sandbox images`` workflow builds the image and runs this file.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.project_toolchains import detect_tool_pins

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("AGENT_FORGE_TEST_UNIVERSAL_IMAGE"),
        reason="set AGENT_FORGE_TEST_UNIVERSAL_IMAGE to the universal image to run",
    ),
]

_IMAGE = os.environ.get("AGENT_FORGE_TEST_UNIVERSAL_IMAGE", "")


@pytest.mark.asyncio
async def test_go_mod_version_is_installed_and_session_stays_offline(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/x\n\ngo 1.26\n", encoding="utf-8")
    (tmp_path / ".nvmrc").write_text("22\n", encoding="utf-8")
    # A registry tool published on GitHub releases (aqua backend).
    (tmp_path / ".tool-versions").write_text("shellcheck 0.10.0\n", encoding="utf-8")
    pins = [pin.spec for pin in detect_tool_pins(tmp_path).pins]
    sandbox = DockerSandbox()
    await sandbox.start(
        str(tmp_path),
        SandboxConfig(image=_IMAGE, toolchain_pins=pins, setup_timeout_seconds=600),
    )
    try:
        go = await sandbox.exec("go version")
        assert go.exit_code == 0, go.stderr
        assert "go1.26" in go.stdout
        node = await sandbox.exec("node --version")
        assert node.exit_code == 0, node.stderr
        assert node.stdout.startswith("v22.")
        shellcheck = await sandbox.exec("shellcheck --version")
        assert shellcheck.exit_code == 0, shellcheck.stderr
        assert "0.10.0" in shellcheck.stdout
        offline = await sandbox.exec("curl -sS -m 5 https://nodejs.org/ -o /dev/null")
        assert offline.exit_code != 0
    finally:
        await sandbox.stop()


@pytest.mark.asyncio
async def test_setup_command_cannot_reach_hosts_outside_the_registries(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/x\n\ngo 1.26\n", encoding="utf-8")
    sandbox = DockerSandbox()
    with pytest.raises(SandboxStartupError, match="setup_command failed"):
        await sandbox.start(
            str(tmp_path),
            SandboxConfig(
                image=_IMAGE,
                toolchain_pins=["go@1.26"],
                # The toolchain hosts were open for the step before; this one must not be.
                setup_command="curl -fsS -m 10 https://dl.google.com/ -o /dev/null",
                setup_timeout_seconds=600,
            ),
        )
