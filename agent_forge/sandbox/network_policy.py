"""Sandbox network modes and the egress policy each one enforces (RFC-008).

A network mode names what a sandbox may reach. Every mode except ``off`` runs
through the host egress proxy on an internal network, so the mode is enforced
for every process, not only for tools that honour ``HTTP_PROXY``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from agent_forge.sandbox.egress_proxy import validate_egress_domain

NetworkMode = Literal["off", "registries", "allowlist", "open"]
NETWORK_MODES: tuple[str, ...] = get_args(NetworkMode)

# Package registry hosts per ecosystem. Keep this list short and read-only:
# each host only serves downloads, and upload or publish endpoints that live on
# separate hosts (upload.pypi.org, crates.io API, Maven staging) stay out.
REGISTRY_HOSTS: dict[str, tuple[str, ...]] = {
    "python": ("pypi.org", "files.pythonhosted.org"),
    "node": ("registry.npmjs.org", "registry.yarnpkg.com"),
    "go": ("proxy.golang.org", "sum.golang.org"),
    "rust": ("index.crates.io", "static.crates.io"),
    "jvm": ("repo.maven.apache.org", "repo1.maven.org", "plugins.gradle.org"),
}

# Files whose presence at the workspace root marks an ecosystem.
_ECOSYSTEM_MARKERS: dict[str, tuple[str, ...]] = {
    "python": (
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "uv.lock",
        "poetry.lock",
    ),
    "node": ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock"),
    "go": ("go.mod",),
    "rust": ("Cargo.toml",),
    "jvm": ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle"),
}

EXACT_HOSTS_MODE = ""
"""Pass as the mode with hosts to allow exactly those hosts and no registries (ADR-055)."""

_READ_ONLY_METHODS = frozenset({"GET", "HEAD"})
_WEB_PORTS = frozenset({80, 443})


@dataclass(frozen=True)
class EgressPolicy:
    """What the egress proxy lets a sandbox reach.

    Attributes:
        mode: The network mode this policy implements.
        domains: Allowed hostnames or ``*.suffix`` rules (ignored when
            ``allow_any_public`` is set).
        allow_any_public: Allow any public host. Private, loopback, link-local
            and metadata addresses stay blocked in every mode.
        ports: Allowed destination ports; empty means any port.
        http_methods: Methods allowed on plain-HTTP requests; ``None`` means any.
            HTTPS tunnels are opaque, so this cannot restrict their methods.
    """

    mode: NetworkMode
    domains: tuple[str, ...] = ()
    allow_any_public: bool = False
    ports: frozenset[int] = _WEB_PORTS
    http_methods: frozenset[str] | None = None

    def describe(self) -> str:
        """One line for prompts and logs, such as ``registries: pypi.org, ...``."""
        if self.allow_any_public:
            return "open: any public host"
        return f"{self.mode}: {', '.join(self.domains)}"


def detect_ecosystems(repo_path: str | Path) -> tuple[str, ...]:
    """Return the ecosystems whose marker files sit at the workspace root."""
    root = Path(repo_path)
    found: list[str] = []
    for ecosystem, markers in _ECOSYSTEM_MARKERS.items():
        if any((root / marker).is_file() for marker in markers):
            found.append(ecosystem)
            continue
        if ecosystem == "python" and any(root.glob("requirements*.txt")):
            found.append(ecosystem)
    return tuple(found)


def registry_domains(ecosystems: tuple[str, ...]) -> tuple[str, ...]:
    """Registry hosts for *ecosystems*; every known registry when none are given."""
    selected = ecosystems or tuple(REGISTRY_HOSTS)
    hosts: list[str] = []
    for ecosystem in selected:
        for host in REGISTRY_HOSTS.get(ecosystem, ()):
            if host not in hosts:
                hosts.append(host)
    return tuple(hosts)


def validate_network_mode(raw: str) -> str:
    """Normalize a network mode name; ``""`` means "derive from legacy fields"."""
    cleaned = raw.strip().lower()
    if cleaned and cleaned not in NETWORK_MODES:
        msg = f"Unknown sandbox network mode {raw!r}; use one of: {', '.join(NETWORK_MODES)}"
        raise ValueError(msg)
    return cleaned


def effective_network_mode(
    network_mode: str, *, network_enabled: bool, allowed_egress_domains: list[str]
) -> str:
    """Resolve the mode a sandbox runs in.

    An explicit ``network_mode`` wins. Without one, the legacy fields decide:
    an allowlist means ``allowlist``; ``network_enabled`` alone means the
    unproxied bridge network, reported as ``"legacy-open"``; otherwise ``off``.
    """
    mode = validate_network_mode(network_mode)
    if mode:
        return mode
    if allowed_egress_domains:
        return "allowlist"
    if network_enabled:
        return "legacy-open"
    return "off"


def resolve_egress_policy(
    network_mode: str,
    *,
    network_enabled: bool,
    allowed_egress_domains: list[str],
    repo_path: str | Path,
) -> EgressPolicy | None:
    """Build the proxy policy for a sandbox, or ``None`` when no proxy runs.

    ``None`` covers ``off`` (no network at all) and the legacy unproxied
    network. The explicit ``allowlist`` mode adds the workspace's registries
    to the listed hosts; the legacy allowlist (no ``network_mode``) keeps
    exactly the listed hosts.
    """
    mode = effective_network_mode(
        network_mode,
        network_enabled=network_enabled,
        allowed_egress_domains=allowed_egress_domains,
    )
    user_domains = tuple(validate_egress_domain(item) for item in allowed_egress_domains)
    if mode in {"off", "legacy-open"}:
        return None
    if mode == "open":
        return EgressPolicy(mode="open", allow_any_public=True, ports=frozenset())
    registries = registry_domains(detect_ecosystems(repo_path))
    if mode == "registries":
        return EgressPolicy(mode="registries", domains=registries, http_methods=_READ_ONLY_METHODS)
    explicit = bool(validate_network_mode(network_mode))
    domains = _dedupe((*registries, *user_domains) if explicit else user_domains)
    if not domains:
        msg = "Network mode 'allowlist' needs at least one allowed egress domain"
        raise ValueError(msg)
    return EgressPolicy(mode="allowlist", domains=domains)


def _dedupe(items: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def describe_egress(config: object, repo_path: str | Path | None) -> str:
    """Describe a sandbox config's enforced egress for the agent prompt.

    Returns ``""`` when no proxy runs (network off or the legacy open network),
    or when the config is invalid; the sandbox start reports that error.
    """
    try:
        policy = resolve_egress_policy(
            str(getattr(config, "network_mode", "") or ""),
            network_enabled=bool(getattr(config, "network_enabled", False)),
            allowed_egress_domains=list(getattr(config, "allowed_egress_domains", []) or []),
            repo_path=repo_path or ".",
        )
    except ValueError:
        return ""
    return policy.describe() if policy is not None else ""
