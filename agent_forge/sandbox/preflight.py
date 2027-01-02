"""Quick checks that a sandbox backend can start on this machine.

``agent-forge doctor`` uses them to tell a new user what is missing before a
first run fails. They only read state or start a throwaway process: they never
change the host.
"""

from __future__ import annotations

import json
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_forge.host_programs import find_program, only_inside_project, why_missing

_APPARMOR_USERNS_SYSCTL = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
_PROBE_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class PreflightResult:
    """Outcome of one backend check. ``hint`` says how to fix a failure."""

    ok: bool
    detail: str
    hint: str = ""


def check_bwrap() -> PreflightResult:
    """Check that bubblewrap is installed and can create a sandbox here.

    The probe starts ``true`` with the same namespaces a sandbox uses. Ubuntu
    23.10 and later block this by default through AppArmor, which shows up
    only when the probe runs, not when ``bwrap`` is merely installed.
    """
    if platform.system() != "Linux":
        return PreflightResult(False, "Bubblewrap runs on Linux only", "Use Docker instead.")
    bwrap = find_program("bwrap")
    if only_inside_project("bwrap"):
        return PreflightResult(False, why_missing("bwrap"), "")
    if bwrap is None:
        return PreflightResult(
            False,
            "bwrap is not installed",
            "Install it: sudo apt install bubblewrap (or your distro's package).",
        )
    argv = [
        bwrap,
        "--unshare-pid",
        "--unshare-net",
        "--ro-bind",
        "/",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "true",
    ]
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv, no shell
            argv, capture_output=True, text=True, timeout=_PROBE_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return PreflightResult(False, f"bwrap could not start: {exc}", "")
    if result.returncode == 0:
        if only_inside_project("nsenter"):
            return PreflightResult(False, why_missing("nsenter"), "")
        if find_program("nsenter") is None:
            return PreflightResult(
                False,
                "nsenter is not installed",
                "Install util-linux (sudo apt install util-linux), which provides nsenter.",
            )
        from agent_forge.sandbox.seccomp import native_arch

        if native_arch() is None:
            return PreflightResult(
                False,
                f"no seccomp filter exists for the {platform.machine()} CPU",
                "Use Docker on this machine.",
            )
        return PreflightResult(True, f"bwrap works ({bwrap})")
    error = (result.stderr or result.stdout).strip().splitlines()
    detail = f"bwrap is installed but cannot create a sandbox: {error[-1] if error else ''}"
    if _apparmor_blocks_userns():
        hint = (
            "AppArmor blocks unprivileged user namespaces on this machine (Ubuntu 23.10+). "
            "Use Docker, or allow bwrap with an AppArmor profile: see "
            "docs/getting-started.md#bubblewrap-fails-on-ubuntu."
        )
    else:
        hint = "Check that unprivileged user namespaces are enabled, or use Docker."
    return PreflightResult(False, detail.rstrip(": "), hint)


def check_forge() -> PreflightResult:
    """Check that the ``forge-sandbox`` launcher is installed and can run here (RFC-016).

    ``forge-sandbox check`` creates the namespaces and mounts a launch needs and
    reports what is missing. It replaces ``bwrap`` and ``nsenter`` only, so the
    caller still needs the seccomp filter for this CPU.
    """
    from agent_forge.sandbox.forge import forge_sandbox_missing, forge_sandbox_path

    if platform.system() != "Linux":
        return PreflightResult(False, "forge-sandbox runs on Linux only", "")
    binary = forge_sandbox_path()
    if binary is None:
        return PreflightResult(False, forge_sandbox_missing(), "")
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [binary, "check"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return PreflightResult(False, "forge-sandbox could not start: it did not answer", "")
    except OSError as exc:
        # The error's own words: the reason is shown to everyone in a session.
        return PreflightResult(False, f"forge-sandbox could not start: {exc.strerror}", "")
    if result.returncode != 0:
        return PreflightResult(False, _forge_refusal(result.stdout), _forge_hint())
    from agent_forge.sandbox.launch_spec import SPEC_VERSION

    try:
        spoken = json.loads(result.stdout).get("spec_version")
    except (ValueError, AttributeError):
        spoken = None
    if spoken != SPEC_VERSION:
        return PreflightResult(
            False,
            f"forge-sandbox reads launch spec {spoken}, and this version writes {SPEC_VERSION}",
            "Install the forge-sandbox that came with this version of Agent Forge.",
        )
    from agent_forge.sandbox.seccomp import native_arch

    if native_arch() is None:
        return PreflightResult(
            False, f"no seccomp filter exists for the {platform.machine()} CPU", ""
        )
    return PreflightResult(True, f"forge-sandbox works ({binary})")


def _forge_refusal(report: str) -> str:
    """Why ``forge-sandbox check`` failed, from its JSON report."""
    try:
        fields = json.loads(report)
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        return "forge-sandbox is installed but its check gave no report"
    reasons = [
        str(value) for key, value in sorted(fields.items()) if key.endswith("_error") and value
    ]
    return "forge-sandbox is installed but cannot create a sandbox: " + (
        "; ".join(reasons) or "no reason given"
    )


def _forge_hint() -> str:
    if _apparmor_blocks_userns():
        return (
            "AppArmor blocks unprivileged user namespaces on this machine (Ubuntu 23.10+): "
            "allow forge-sandbox with an AppArmor profile, see docs/features/forge-sandbox.md."
        )
    return "It needs Linux 5.12 or later with unprivileged user namespaces."


def check_native() -> PreflightResult:
    """Check that the operating system's own sandbox can run here (ADR-039).

    Linux and WSL2 use bubblewrap, macOS uses Seatbelt. Other platforms have
    no native backend, so the check fails and the caller refuses to start
    (fail closed).
    """
    system = platform.system()
    if system == "Linux":
        return check_bwrap()
    if system == "Darwin":
        return check_seatbelt()
    return PreflightResult(
        False,
        f"no native sandbox exists for {system or 'this platform'}",
        "Run Agent Forge inside WSL2, or use Docker.",
    )


def check_seatbelt() -> PreflightResult:
    """Check that ``sandbox-exec`` exists and can apply a profile here (#480).

    It fails inside another sandbox, because Seatbelt profiles cannot nest.
    """
    exe = "/usr/bin/sandbox-exec"
    if not Path(exe).exists():
        return PreflightResult(False, "sandbox-exec is missing", "Use Docker.")
    try:
        probe = subprocess.run(  # noqa: S603 - fixed argv
            [exe, "-p", "(version 1)(allow default)", "/usr/bin/true"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return PreflightResult(False, f"sandbox-exec did not run: {exc}", "Use Docker.")
    if probe.returncode != 0:
        detail = (probe.stderr or "").strip() or f"exit {probe.returncode}"
        return PreflightResult(
            False,
            f"sandbox-exec cannot apply a profile here: {detail}",
            "Seatbelt cannot run inside another sandbox. Use Docker.",
        )
    return PreflightResult(True, "Seatbelt (sandbox-exec) works")


def _apparmor_blocks_userns() -> bool:
    try:
        return _APPARMOR_USERNS_SYSCTL.read_text().strip() == "1"
    except OSError:
        return False


def _make_target(image: str) -> str:
    """The ``make`` target that builds a bundled image, by its tag."""
    tag = image.rsplit(":", 1)[-1] if ":" in image else "latest"
    if not image.startswith("agent-forge-sandbox") or tag == "latest":
        return "build-sandbox"
    return f"build-sandbox-{tag}"


def check_docker(image: str, *, runtime: str = "") -> PreflightResult:
    """Check that the Docker daemon answers, has *runtime* if one is set, and has *image*."""
    try:
        import docker
        from docker.errors import ImageNotFound
    except ImportError:  # pragma: no cover - docker is a core dependency
        return PreflightResult(False, "the docker Python package is missing", "")
    try:
        client = docker.from_env()
    except Exception:  # noqa: BLE001 — any failure means no reachable daemon
        return PreflightResult(
            False,
            "Docker is not running or not installed",
            "Start Docker (Docker Desktop on macOS and Windows), or use Bubblewrap on Linux.",
        )
    try:
        client.ping()
        if runtime and runtime not in (client.info().get("Runtimes") or {}):
            return PreflightResult(
                False,
                f"Docker works, but it has no {runtime!r} container runtime",
                "Install gVisor and run `sudo runsc install`, then reload Docker. "
                "See docs/features/gvisor-runtime.md.",
            )
        try:
            client.images.get(image)
        except ImageNotFound:
            return PreflightResult(
                False,
                f"Docker works, but the sandbox image {image} is not built",
                f"Build it once from your clone: make {_make_target(image)}",
            )
    except Exception as exc:  # noqa: BLE001
        return PreflightResult(False, f"Docker did not answer: {exc}", "Start Docker.")
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    via = f" and runs it under {runtime}" if runtime else ""
    return PreflightResult(True, f"Docker works{via}, and {image} is built")
