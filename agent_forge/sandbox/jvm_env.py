"""Make JVM build tools work inside the sandbox (#636).

Maven does not read ``HOME`` or ``HTTPS_PROXY``. It takes its home from the
JVM's ``user.home``, which comes from the user database, and its proxy from
``settings.xml``. The bwrap and Docker sandboxes make the user database name the
sandbox home (:mod:`agent_forge.sandbox.passwd_view`); the macOS one does not. Without
help, every ``mvn`` command there fails with "Could not create local repository".

This module builds the ``MAVEN_OPTS`` that fix that:

* ``user.home`` points at the sandbox's writable home, so the local
  repository and ``settings.xml`` live there.
* The host's ``~/.m2/repository`` shows in that home as a view of symlinks
  (:mod:`agent_forge.sandbox.host_cache_view`), so every resolver, Quarkus's
  included, finds what the user already downloaded. Only when no view could
  be built is the host repository a read-only *tail* (Maven 3.9+), which some
  plugins ignore. Nothing in the host cache can be changed.
* With the egress proxy on, a generated ``settings.xml`` names the proxy.
  Downloads run one at a time, because Maven's parallel transfers race on
  proxy authentication and fail with HTTP 407.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

from agent_forge.contained_files import write_file

#: Host directory, relative to the user's home, offered read-only as Maven's tail.
MAVEN_HOST_REPOSITORY = ".m2/repository"

_SERIAL_DOWNLOADS = ("-Daether.connector.basic.threads=1", "-Dmaven.artifact.threads=1")


def host_maven_repository(home: Path | None = None) -> str | None:
    """The host's Maven repository path when it exists, resolved, else ``None``."""
    path = (home or Path.home()) / MAVEN_HOST_REPOSITORY
    try:
        return str(path.resolve()) if path.is_dir() else None
    except OSError:
        return None


def maven_settings_xml(proxy_url: str) -> str:
    """A ``settings.xml`` that sends Maven's HTTP and HTTPS through *proxy_url*."""
    parts = urlsplit(proxy_url)
    fields = [
        ("active", "true"),
        ("host", parts.hostname or "127.0.0.1"),
        ("port", str(parts.port or 80)),
    ]
    if parts.username:
        fields.append(("username", unquote(parts.username)))
        fields.append(("password", unquote(parts.password or "")))
    fields.append(("nonProxyHosts", "localhost|127.0.0.1"))
    blocks = []
    for protocol in ("https", "http"):
        inner = "".join(f"<{name}>{escape(value)}</{name}>" for name, value in fields)
        block = f"<proxy><id>agent-forge-{protocol}</id><protocol>{protocol}</protocol>{inner}"
        blocks.append(block + "</proxy>")
    return f"<settings><proxies>{''.join(blocks)}</proxies></settings>\n"


def write_maven_settings(root: Path, proxy_url: str, *, home: str = "") -> bool:
    """Write the proxy ``settings.xml`` for a sandbox home and report success.

    Sandboxed commands can change everything below *root*, so no symbolic link
    there is followed: the file is always written inside *root*.

    Args:
        root: Host path of the folder mounted into the sandbox.
        proxy_url: The egress proxy, with its credentials.
        home: The sandbox home relative to *root*; empty when *root* is the home.
    """
    target = (Path(home) / ".m2" / "settings.xml").as_posix()
    try:
        write_file(root, target, maven_settings_xml(proxy_url).encode(), mode=0o600)
    except OSError:
        return False
    return True


def maven_opts(home: str, *, tail: str | None = None, proxied: bool = False) -> str:
    """``MAVEN_OPTS`` for a sandbox whose writable home is *home*.

    Args:
        home: The sandbox's writable ``HOME``.
        tail: A read-only repository to resolve from before the network.
        proxied: Downloads go through the egress proxy named in ``settings.xml``.
    """
    opts = [f"-Duser.home={home}"]
    if tail:
        opts.append(f"-Dmaven.repo.local.tail={tail}")
        opts.append("-Dmaven.repo.local.tail.ignoreAvailability=true")
    if proxied:
        opts.extend(_SERIAL_DOWNLOADS)
    return " ".join(opts)


def apply_maven_env(env: dict[str, str], *, tail: str | None = None, proxied: bool = False) -> None:
    """Add the sandbox's ``MAVEN_OPTS`` to *env*, after any the project set itself."""
    home = env.get("HOME", "")
    if not home:
        return
    ours = maven_opts(home, tail=tail, proxied=proxied)
    existing = env.get("MAVEN_OPTS", "").strip()
    env["MAVEN_OPTS"] = f"{ours} {existing}".strip()


__all__ = [
    "MAVEN_HOST_REPOSITORY",
    "apply_maven_env",
    "host_maven_repository",
    "maven_opts",
    "maven_settings_xml",
    "write_maven_settings",
]
