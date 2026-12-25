"""Read the toolchain versions a project pins, without running any of its code.

Docker sandboxes use one universal image. When a project pins a version that
the image does not ship (in ``mise.toml``, ``.tool-versions`` or one of
:data:`VERSION_FILES`), a setup step installs it with ``mise`` before the session starts (#478).

Only a file whose purpose is to choose the version counts. A manifest that states
the oldest version it supports pins nothing: the project runs on the image's
toolchain, and the tool itself asks for a newer one when it needs it.

The pins are parsed here, in the trusted host process, and passed to ``mise``
as explicit ``tool@version`` arguments. ``mise`` therefore never loads the
project's own config during setup, so a hostile ``mise.toml`` cannot run hooks
or plugins while the setup step has network access.
"""

from __future__ import annotations

import re
import shlex
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.sandbox.devcontainer import describe_skipped_setup

if TYPE_CHECKING:
    from agent_forge.sandbox.base import SandboxConfig

#: Other names files use for the same tool.
_TOOL_ALIASES: dict[str, str] = {"nodejs": "node", "golang": "go"}

#: Files that choose one tool's version: the file, the tool as mise names it, and
#: where the version is: ``""`` for the first line, else a dotted key of a TOML file.
VERSION_FILES: tuple[tuple[str, str, str], ...] = (
    (".nvmrc", "node", ""),
    (".node-version", "node", ""),
    (".python-version", "python", ""),
    ("rust-toolchain.toml", "rust", "toolchain.channel"),
    ("rust-toolchain", "rust", ""),
)

#: mise backends allowed during setup. They download prebuilt, checksummed
#: binaries (``aqua`` also verifies signatures) or build from the tool's own
#: release. Plugin and package backends (``asdf``, ``vfox``, ``npm``, ``pipx``,
#: ``cargo``, ``go``, ``gem``) run third-party scripts, so they stay off.
ALLOWED_BACKENDS: tuple[str, ...] = ("core", "aqua", "ubi", "github")

#: Official download hosts of tools that do not ship from GitHub releases.
TOOLCHAIN_HOSTS: dict[str, tuple[str, ...]] = {
    "node": ("nodejs.org",),
    "go": ("go.dev", "dl.google.com"),
    "rust": ("static.rust-lang.org",),
    "java": ("mise-java.jdx.dev", "api.adoptium.net"),
    "ruby": ("cache.ruby-lang.org",),
    "deno": ("dl.deno.land",),
    "zig": ("ziglang.org",),
}

#: Hosts every install may need: the mise version index and GitHub releases,
#: where most tools in the mise registry (and Python builds) are published.
MISE_HOSTS: tuple[str, ...] = (
    "mise-versions.jdx.dev",
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)

_TOOL = re.compile(r"^(?:([a-z]+):)?([A-Za-z0-9][A-Za-z0-9._/-]{0,80})$")
_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}$")
_MAX_FILE_BYTES = 64 * 1024


@dataclass(frozen=True)
class ToolPin:
    """One pinned tool version and the file that asked for it."""

    tool: str
    version: str
    source: str

    @property
    def spec(self) -> str:
        """``tool@version`` as mise takes it."""
        return f"{self.tool}@{self.version}"


@dataclass(frozen=True)
class ToolchainPlan:
    """What a project pins, and what Agent Forge will not install for it."""

    pins: tuple[ToolPin, ...] = ()
    skipped: tuple[str, ...] = ()
    """``tool@version (file)`` entries that need a backend not allowed in setup."""

    def install_command(self) -> str:
        """The setup command, or ``""`` when nothing is pinned.

        It runs from ``/tmp`` so mise loads no config from the workspace.
        ``mise use --global`` records the versions in ``MISE_CONFIG_DIR``,
        which the session reuses.
        """
        if not self.pins:
            return ""
        specs = " ".join(shlex.quote(pin.spec) for pin in self.pins)
        backends = ",".join(ALLOWED_BACKENDS)
        return f"cd /tmp && MISE_ENABLE_BACKENDS={backends} mise use --global {specs}"

    def egress_domains(self) -> tuple[str, ...]:
        """Hosts the install step may reach (read-only use)."""
        hosts: list[str] = []
        for host in (
            *MISE_HOSTS,
            *(h for pin in self.pins for h in TOOLCHAIN_HOSTS.get(pin.tool, ())),
        ):
            if host not in hosts:
                hosts.append(host)
        return tuple(hosts) if self.pins else ()


#: What the universal image ships (keep in step with ``Dockerfile.universal``).
UNIVERSAL_RUNTIMES: tuple[str, ...] = (
    "Python 3.13 with pip, uv, pytest, ruff and mypy",
    "Node.js 22 with npm, pnpm and yarn",
    "Go (latest stable when the image was built)",
    "Rust stable with cargo, rustfmt and clippy",
    "build-essential, git, jq and ripgrep",
)


def describe_toolchains(
    backend: str, image: str, toolchain: str, pins: list[str] | tuple[str, ...]
) -> str:
    """Say which toolchains a universal-image sandbox has, or ``""`` for other images.

    Args:
        backend: The sandbox backend; only Docker runs the image.
        image: The sandbox image.
        toolchain: The resolved toolchain preset.
        pins: ``tool@version`` specs installed with mise at setup.

    Returns:
        One line for the system prompt, so the agent does not probe or reinstall.
    """
    if backend != "docker" or (toolchain != "universal" and not image.endswith(":universal")):
        return ""
    line = "Preinstalled: " + "; ".join(UNIVERSAL_RUNTIMES) + "."
    valid = plan_from_specs(list(pins)).pins
    if valid:
        specs = ", ".join(pin.spec for pin in valid)
        line += f" The project's pinned versions are installed and come first on PATH: {specs}."
    return line


def describe_tools(config: SandboxConfig) -> str:
    """Say for the system prompt which tools the sandbox has, and which it may lack.

    Returns:
        ``""`` when there is nothing to say.
    """
    tools = describe_toolchains(
        config.backend, config.image, config.toolchain, config.toolchain_pins
    )
    skipped = describe_skipped_setup(config)
    if skipped:
        skipped += (
            " If the task needs one of them, read the file and set up what you need yourself, in "
            "a folder you can write. Installs into system folders fail, because these are "
            "read-only: then tell the user what is missing."
        )
    return " ".join(part for part in (tools, skipped) if part)


def plan_from_specs(specs: list[str] | tuple[str, ...]) -> ToolchainPlan:
    """Rebuild a plan from ``tool@version`` specs, dropping any that are invalid."""
    pins: list[ToolPin] = []
    for spec in specs:
        raw_tool, _, raw_version = spec.partition("@")
        tool = _normalize_tool(raw_tool)
        version = _normalize_version(raw_version)
        if tool is not None and version is not None:
            pins.append(ToolPin(tool, version, "config"))
    return ToolchainPlan(pins=tuple(pins))


def detect_tool_pins(repo_path: str | Path) -> ToolchainPlan:
    """Collect pinned versions from the project's top-level files.

    Precedence per tool: ``mise.toml``/``.mise.toml``, then ``.tool-versions``,
    then :data:`VERSION_FILES`. Unreadable or malformed files are ignored.
    """
    root = Path(repo_path)
    if not root.is_dir():
        return ToolchainPlan()
    found: dict[str, ToolPin] = {}
    skipped: list[str] = []

    def add(raw_tool: str, raw_version: str, source: str) -> None:
        version = _normalize_version(raw_version)
        if version is None:
            return
        tool = _normalize_tool(raw_tool)
        if tool is None:
            entry = f"{raw_tool.strip()}@{version} ({source})"
            if entry not in skipped:
                skipped.append(entry)
            return
        found.setdefault(tool, ToolPin(tool, version, source))

    for raw_tool, raw_version, source in _raw_pins(root):
        add(raw_tool, raw_version, source)
    return ToolchainPlan(pins=tuple(found.values()), skipped=tuple(skipped))


def _raw_pins(root: Path) -> list[tuple[str, str, str]]:
    """Every ``(tool, version, file)`` pin, highest precedence first."""
    pins: list[tuple[str, str, str]] = []
    for name in ("mise.toml", ".mise.toml"):
        pins.extend((tool, version, name) for tool, version in _mise_toml_tools(root / name))
    for tool, version in _tool_versions(root / ".tool-versions"):
        pins.append((tool, version, ".tool-versions"))
    for name, tool, key in VERSION_FILES:
        found = _toml_text(root / name, key) if key else _first_line(root / name)
        if found:
            pins.append((tool, found, name))
    return pins


def _normalize_tool(raw: str) -> str | None:
    """The mise tool name, or ``None`` when its backend is not allowed."""
    match = _TOOL.match(raw.strip())
    if match is None:
        return None
    backend, name = match.group(1), match.group(2)
    if backend is not None:
        return f"{backend}:{name}" if backend in ALLOWED_BACKENDS else None
    return _TOOL_ALIASES.get(name.lower(), name)


def _read(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _first_line(path: Path) -> str | None:
    text = _read(path)
    if text is None:
        return None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            return line
    return None


def _normalize_version(raw: str) -> str | None:
    value = raw.strip()
    if value.startswith("lts/"):
        return "lts"
    if value[:1] in {"v", "V"} and value[1:2].isdigit():
        value = value[1:]
    return value if _VERSION.match(value) else None


def _mise_toml_tools(path: Path) -> list[tuple[str, str]]:
    text = _read(path)
    if text is None:
        return []
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []
    tools = data.get("tools")
    if not isinstance(tools, dict):
        return []
    out: list[tuple[str, str]] = []
    for tool, value in tools.items():
        version = _mise_value(value)
        if isinstance(tool, str) and version:
            out.append((tool, version))
    return out


def _mise_value(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        return _mise_value(value[0])
    if isinstance(value, dict):
        inner = value.get("version")
        return inner if isinstance(inner, str) else None
    return None


def _tool_versions(path: Path) -> list[tuple[str, str]]:
    text = _read(path)
    if text is None:
        return []
    out: list[tuple[str, str]] = []
    for raw in text.splitlines():
        parts = raw.split("#", 1)[0].split()
        if len(parts) >= 2:
            out.append((parts[0], parts[1]))
    return out


def _toml_text(path: Path, key: str) -> str | None:
    """The text at the dotted *key* of a TOML file, if there is one."""
    try:
        value: Any = tomllib.loads(_read(path) or "")
    except tomllib.TOMLDecodeError:
        return None
    for part in key.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value if isinstance(value, str) else None
