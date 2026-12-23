"""Describe a git remote: its host, its path and its web page, without credentials."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

# scp-like syntax: [user@]host:path, where host has no slash before the colon.
_SCP_RE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>.+)$")


@dataclass
class RemoteInfo:
    """A remote, described for display. ``url`` never carries credentials."""

    name: str
    url: str
    host: str = ""
    kind: str = "other"
    path: str = ""
    web_url: str = ""
    links: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON shape sent to Studio."""
        return {
            "name": self.name,
            "url": self.url,
            "host": self.host,
            "kind": self.kind,
            "path": self.path,
            "web_url": self.web_url,
            "links": self.links,
        }


def _host_kind(host: str) -> str:
    lowered = host.lower()
    if lowered == "github.com" or lowered.startswith("github."):
        return "github"
    if "gitlab" in lowered:
        return "gitlab"
    if lowered == "bitbucket.org":
        return "bitbucket"
    return "other"


def describe_remote(name: str, raw_url: str) -> RemoteInfo:
    """Describe a remote URL: its host, the kind of host, and its web page.

    Args:
        name: The remote's name, such as ``origin``.
        raw_url: The URL from git config. It may hold credentials.

    Returns:
        The remote with credentials removed. ``kind`` is ``github``,
        ``gitlab``, ``bitbucket``, ``local`` or ``other``.
    """
    url = raw_url.strip()
    if "://" not in url:
        scp = _SCP_RE.match(url)
        # A Windows path such as C:\repo also matches; one letter is no host.
        if scp and len(scp.group("host")) > 1:
            host, path = scp.group("host"), scp.group("path")
            clean = f"{host}:{path}"
            return _finish(name, clean, host, path, f"https://{host}")
        return RemoteInfo(name=name, url=url, kind="local", path=url)
    parts = urlsplit(url)
    if parts.scheme == "file" or not parts.hostname:
        return RemoteInfo(name=name, url=url, kind="local", path=parts.path or url)
    host = parts.hostname
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    clean = f"{parts.scheme}://{netloc}{parts.path}"
    web_netloc = netloc if parts.scheme in {"http", "https"} else host
    web_scheme = parts.scheme if parts.scheme in {"http", "https"} else "https"
    return _finish(name, clean, host, parts.path, f"{web_scheme}://{web_netloc}")


def _finish(name: str, clean: str, host: str, path: str, origin: str) -> RemoteInfo:
    path = path.strip("/").removesuffix(".git").strip("/")
    web_url = f"{origin}/{path}" if path else ""
    return RemoteInfo(
        name=name,
        url=clean,
        host=host,
        kind=_host_kind(host),
        path=path,
        web_url=web_url,
    )
