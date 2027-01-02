"""``agent-forge doctor``: check what a first run needs on this machine.

Each check reports what it found and, when something is missing, the one
command or step that fixes it. Checks only read state: nothing is installed or
changed.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_forge.host_programs import (
    find_program,
    harness_code_inside,
    why_missing,
    work_tree_top,
)
from agent_forge.llm.credentials import resolve_api_key
from agent_forge.sandbox.preflight import (
    PreflightResult,
    check_bwrap,
    check_docker,
    check_forge,
    check_native,
    check_seatbelt,
)
from agent_forge.sandbox.toolchain import resolve_sandbox_image

if TYPE_CHECKING:
    from agent_forge.config import ForgeConfig

Status = Literal["ok", "missing", "optional"]
MIN_PYTHON = (3, 11)
MIN_NODE_MAJOR = 22


@dataclass(frozen=True)
class DoctorCheck:
    """One line of the doctor report.

    ``missing`` blocks real runs; ``optional`` only affects one feature.
    """

    name: str
    status: Status
    detail: str
    hint: str = ""


def run_checks(cfg: ForgeConfig, *, studio_app: Path | None = None) -> list[DoctorCheck]:
    """Return every check, in the order a new user sets things up."""
    checks = [_check_python(), _check_git(), _check_sandbox(cfg), _check_model_key(cfg)]
    checks.extend(_check_own_place())
    if studio_app is not None and (studio_app / "package.json").is_file():
        checks.append(_check_studio(studio_app))
    return checks


def _check_python() -> DoctorCheck:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= MIN_PYTHON:
        return DoctorCheck("Python", "ok", f"Python {version}")
    return DoctorCheck(
        "Python", "missing", f"Python {version} is too old", "Install Python 3.11 or newer."
    )


def _check_own_place() -> list[DoctorCheck]:
    """A line when Agent Forge is installed inside the project of the current folder."""
    code = harness_code_inside(work_tree_top(Path.cwd()))
    if code is None:
        return []
    return [
        DoctorCheck(
            "Installation",
            "optional",
            f"Agent Forge runs from inside this project ({code}), where an agent can change it",
            "Install it outside the projects you open with it.",
        )
    ]


def _check_git() -> DoctorCheck:
    git = find_program("git")
    if git is None:
        return DoctorCheck("Git", "missing", why_missing("git"), "Install Git.")
    return DoctorCheck("Git", "ok", git)


def _from_preflight(name: str, result: PreflightResult) -> DoctorCheck:
    return DoctorCheck(name, "ok" if result.ok else "missing", result.detail, result.hint)


def _session_image(cfg: ForgeConfig) -> str:
    """The image a Docker session for a project folder runs on (ADR-040)."""
    try:
        image, _ = resolve_sandbox_image(
            cfg.sandbox.image, toolchain=cfg.sandbox.toolchain, repo_path="."
        )
    except ValueError:
        return cfg.sandbox.image
    return image


def _check_sandbox(cfg: ForgeConfig) -> DoctorCheck:
    check = _check_sandbox_backend(cfg)
    uses_bwrap = check.name in {"Sandbox (bwrap)", "Sandbox (native)", "Sandbox (auto: native)"}
    if getattr(cfg.sandbox, "launcher", "bwrap") != "forge" or check.status != "ok":
        return check
    if not uses_bwrap or sys.platform != "linux":
        detail = f"{check.detail}; sandbox.launcher = 'forge' has no effect on this sandbox"
        return DoctorCheck(check.name, check.status, detail, check.hint)
    forge = check_forge()
    if not forge.ok:
        detail = f"{check.detail}; sandbox.launcher = 'forge' is not used: {forge.detail}"
        return DoctorCheck(check.name, check.status, detail, forge.hint)
    return DoctorCheck(check.name, check.status, f"{check.detail}, launched by forge-sandbox")


def _check_sandbox_backend(cfg: ForgeConfig) -> DoctorCheck:
    backend = cfg.sandbox.backend
    runtime = getattr(cfg.sandbox, "runtime", "")
    if runtime:
        return _check_runtime_sandbox(cfg, backend, runtime)
    if backend == "bwrap":
        return _from_preflight("Sandbox (bwrap)", check_bwrap())
    if backend == "seatbelt":
        return _from_preflight("Sandbox (seatbelt)", check_seatbelt())
    if backend == "native":
        return _from_preflight("Sandbox (native)", check_native())
    if backend == "remote":
        return _check_remote_sandbox(cfg)
    if backend == "docker":
        docker = check_docker(_session_image(cfg))
        check = _from_preflight("Sandbox (docker)", docker)
        if not docker.ok and check_native().ok:
            hint = (
                f"{check.hint} Or use the OS sandbox, which works here: "
                "export AGENT_FORGE_SANDBOX_BACKEND=native"
            )
            return DoctorCheck(check.name, check.status, check.detail, hint.strip())
        return check
    # auto, the default: same order as sandbox.factory.resolve_backend.
    native = check_native()
    if native.ok:
        return _from_preflight("Sandbox (auto: native)", native)
    docker = check_docker(_session_image(cfg))
    if docker.ok:
        return _from_preflight("Sandbox (auto: docker)", docker)
    return DoctorCheck(
        "Sandbox (auto)",
        "missing",
        f"OS sandbox: {native.detail}. Docker: {docker.detail}.",
        native.hint or docker.hint,
    )


def _check_runtime_sandbox(cfg: ForgeConfig, backend: str, runtime: str) -> DoctorCheck:
    """A container runtime such as gVisor means Docker, as ``resolve_backend`` decides."""
    name = f"Sandbox (docker, {runtime})"
    if backend not in {"auto", "docker"}:
        return DoctorCheck(
            name,
            "missing",
            f"sandbox.runtime = {runtime!r} needs Docker, but sandbox.backend is {backend!r}",
            "Set sandbox.backend to 'docker' or 'auto', or clear sandbox.runtime.",
        )
    return _from_preflight(name, check_docker(_session_image(cfg), runtime=runtime))


def _check_remote_sandbox(cfg: ForgeConfig) -> DoctorCheck:
    from agent_forge.llm.errors import SandboxStartupError
    from agent_forge.sandbox.remote import load_remote_provider

    name = "Sandbox (remote)"
    try:
        provider = load_remote_provider(cfg.sandbox.remote_provider)
    except SandboxStartupError as exc:
        return DoctorCheck(name, "missing", str(exc), "See docs/features/remote-sandbox.md.")
    problem = provider.problem()
    if problem:
        return DoctorCheck(name, "missing", problem, "See docs/features/remote-sandbox.md.")
    return DoctorCheck(name, "ok", provider.label or provider.name)


def _check_model_key(cfg: ForgeConfig) -> DoctorCheck:
    provider = cfg.agent.default_provider
    model = cfg.agent.default_model
    name = "Model key"
    settings = cfg.providers.get(provider)
    if settings is None:
        return DoctorCheck(name, "missing", f"unknown provider '{provider}'")
    if not settings.api_key_env:
        return DoctorCheck(name, "ok", f"{provider}/{model} needs no key")
    resolved = resolve_api_key(settings.api_key_env)
    if resolved.value:
        where = "environment" if resolved.source == "env" else "Studio key file"
        return DoctorCheck(
            name, "ok", f"{provider}/{model} uses {settings.api_key_env} (from the {where})"
        )
    return DoctorCheck(
        name,
        "missing",
        f"no key for {provider}/{model}",
        "Export one key: GEMINI_API_KEY (free tier works), ANTHROPIC_API_KEY, "
        "OPENAI_API_KEY, MISTRAL_API_KEY, DEEPSEEK_API_KEY, MOONSHOT_API_KEY or "
        "OPENROUTER_API_KEY. Agent Forge picks the model from it.",
    )


def _node_major(node: str) -> int | None:
    try:
        out = subprocess.run(  # noqa: S603 — fixed argv, no shell
            [node, "--version"], capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.match(r"v(\d+)", out.strip())
    return int(match.group(1)) if match else None


WINDOWS_NODE_HINT = (
    "Only a Windows Node.js was found (under /mnt/). Install Node.js "
    f"{MIN_NODE_MAJOR} or newer inside WSL too (https://nodejs.org or nvm)."
)


def find_node_tools() -> tuple[str | None, str | None, bool]:
    """Return ``(node, npm, windows_only)`` for building Studio's UI.

    In WSL, ``PATH`` often reaches a Windows Node.js under ``/mnt/c``. Its npm
    hangs or fails on a Linux checkout, so it counts as missing, and
    ``windows_only`` says why.
    """
    node, npm = find_program("node"), find_program("npm")
    windows = [path for path in (node, npm) if path and path.startswith("/mnt/")]
    if windows:
        return None, None, True
    return node, npm, False


def _check_studio(app_root: Path) -> DoctorCheck:
    name = "Studio (optional)"
    node, npm, windows_only = find_node_tools()
    built = (app_root / "dist" / "index.html").is_file()
    if node is None or npm is None:
        if built:
            return DoctorCheck(name, "ok", "UI is built; Node.js is needed only to rebuild it")
        return DoctorCheck(
            name,
            "optional",
            "Node.js is not installed, so Studio cannot build its UI",
            WINDOWS_NODE_HINT
            if windows_only
            else f"Install Node.js {MIN_NODE_MAJOR} or newer (https://nodejs.org).",
        )
    major = _node_major(node)
    if major is None or major < MIN_NODE_MAJOR:
        return DoctorCheck(
            name,
            "optional",
            f"Node.js {major or 'unknown'} is too old for Studio",
            f"Install Node.js {MIN_NODE_MAJOR} or newer (https://nodejs.org).",
        )
    state = "UI built" if built else "UI builds on first `agent-forge studio`"
    return DoctorCheck(name, "ok", f"Node.js {major}, {state}")
