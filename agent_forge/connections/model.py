"""What a connection is, and the catalog of services that come ready to connect."""

from __future__ import annotations

import re
import shlex
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_CATALOG_PATH = Path(__file__).with_name("catalog.toml")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SECRET_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "x-api-key"})


class ConnectionSetupError(ValueError):
    """A connection cannot be added, saved or read as asked."""


def validate_name(name: str) -> str:
    """Return *name* when it can name a connection.

    Raises:
        ConnectionSetupError: The name has other characters or is too long.
    """
    if not _NAME_RE.fullmatch(name):
        msg = (
            f"'{name}' cannot name a connection. Use up to 32 lowercase letters, "
            "digits and dashes, starting with a letter or digit."
        )
        raise ConnectionSetupError(msg)
    return name


class ServiceDefinition(BaseModel):
    """How to reach a service, what it offers and what its calls are limited to."""

    model_config = ConfigDict(extra="forbid")

    title: str = ""
    summary: str = ""
    website: str = ""
    url: str = ""
    """Address of an MCP server over HTTP. Empty for a local server."""
    command: str = ""
    """Program that starts a local MCP server over stdio."""
    args: list[str] = Field(default_factory=list)
    program: str = ""
    """Full path of a command-line tool the agent may run."""
    read_commands: list[str] = Field(default_factory=list)
    """Leading words of the tool's commands that run without asking: ``issue list``."""
    headers: dict[str, str] = Field(default_factory=dict)
    """Extra HTTP headers. They are saved in plain text, so they hold no secret."""
    auth: Literal["none", "token", "oauth"] = "none"
    token_env: str = ""
    """Variable through which a local server receives its token."""
    credential: str = ""
    """A stored service credential to use when the connection has no token of its own."""
    token_help: str = ""
    limits: dict[str, str] = Field(default_factory=dict)
    """Arguments fixed to a value. ``{repo.owner}`` stands for a fact about the project."""
    requires: dict[str, str] = Field(default_factory=dict)
    """Project facts that must have these values for the connection to be offered."""
    drop_args: list[str] = Field(default_factory=list)
    """Arguments the agent may not use, such as ones that reach outside the limits."""
    read_tools: list[str] = Field(default_factory=list)
    change_tools: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_transport(self) -> ServiceDefinition:
        if sum(map(bool, (self.url, self.command, self.program))) != 1:
            msg = "Give one of a URL, a server's command or a command-line tool."
            raise ValueError(msg)
        if self.program:
            self._check_program()
        if self.url:
            from urllib.parse import urlsplit

            parts = urlsplit(self.url)
            local = parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
            if not (parts.hostname and (parts.scheme == "https" or local)):
                msg = "The URL must start with https:// (http:// works only for this computer)."
                raise ValueError(msg)
            if parts.username or parts.password:
                msg = "Leave credentials out of the URL; the connection keeps its token apart."
                raise ValueError(msg)
        elif self.auth == "oauth":
            msg = "Browser sign-in works only for a server with a URL."
            raise ValueError(msg)
        elif self.auth == "token" and not self.token_env:
            msg = "Name the variable that the program reads its token from."
            raise ValueError(msg)
        return self

    def _check_program(self) -> None:
        if not Path(self.program).is_absolute():
            msg = "Give the full path of the command-line tool."
            raise ValueError(msg)
        if self.limits:
            msg = "A command-line tool's arguments cannot be fixed. Its changes always ask."
            raise ValueError(msg)
        if any(not item.split() or item.split()[0].startswith("-") for item in self.read_commands):
            msg = "A command that runs without asking must start with a word, like 'issue list'."
            raise ValueError(msg)

    @property
    def where(self) -> str:
        """Its address, or what starts it, for people."""
        return self.url or self.program or shlex.join([self.command, *self.args])

    @field_validator("headers")
    @classmethod
    def _no_secret_headers(cls, value: dict[str, str]) -> dict[str, str]:
        for name in value:
            if name.lower() in _SECRET_HEADERS:
                msg = f"Do not put '{name}' in the headers; sign the connection in instead."
                raise ValueError(msg)
        return value


class Connection(BaseModel):
    """One service the user connected."""

    model_config = ConfigDict(extra="forbid")

    name: str
    catalog: str = ""
    """Catalog entry this connection follows. Empty for one the user described."""
    custom: ServiceDefinition | None = None
    enabled: bool = True
    reviewed: dict[str, str] = Field(default_factory=dict)
    """Tools the user saw, each with a digest of its definition at that time."""
    reads: list[str] = Field(default_factory=list)
    """Reviewed tools the user lets run without asking."""

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return validate_name(value)

    @model_validator(mode="after")
    def _check_source(self) -> Connection:
        if bool(self.catalog) == (self.custom is not None):
            msg = "A connection comes either from the catalog or from its own description."
            raise ValueError(msg)
        return self

    @property
    def service(self) -> ServiceDefinition:
        """How to reach the service: the catalog's current entry, or the user's own.

        Raises:
            ConnectionSetupError: The catalog no longer has the entry.
        """
        if self.custom is not None:
            return self.custom
        entry = load_catalog().get(self.catalog)
        if entry is None:
            msg = f"'{self.catalog}' is not in this version's catalog."
            raise ConnectionSetupError(msg)
        return entry

    @property
    def title(self) -> str:
        """The name people read."""
        return (self.service.title if self.catalog else "") or self.name


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, ServiceDefinition]:
    """Return the services that come ready to connect, by id."""
    raw = tomllib.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    return {key: ServiceDefinition.model_validate(value) for key, value in raw.items()}
