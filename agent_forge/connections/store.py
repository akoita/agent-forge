"""Where connections and their tokens are kept on the user's computer."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from agent_forge import config as _config_mod
from agent_forge.auth import CredentialStore, resolve_service_token
from agent_forge.connections.model import Connection, ConnectionSetupError

if TYPE_CHECKING:
    from collections.abc import Callable

_FILENAME = "connections.json"


def connections_path() -> Path:
    """The user's connections file, or the one ``AGENT_FORGE_CONNECTIONS_FILE`` names."""
    chosen = os.environ.get("AGENT_FORGE_CONNECTIONS_FILE", "").strip()
    return Path(chosen).expanduser() if chosen else _config_mod.USER_CONFIG_DIR / _FILENAME


class ConnectionStore:
    """The user's connections, in a file only they can read. It holds no token."""

    def __init__(self, path: Path | None = None, credentials: CredentialStore | None = None):
        self._path = path or connections_path()
        self._credentials = credentials or CredentialStore(
            self._path.with_name("credentials.json") if path is not None else None
        )

    @property
    def path(self) -> Path:
        """The connections file."""
        return self._path

    @property
    def credentials(self) -> CredentialStore:
        """Where the tokens are kept."""
        return self._credentials

    def server_dir(self, name: str) -> Path:
        """An empty private folder for a local server to start in.

        Starting there, and not in the project, keeps a repository's own files
        from changing how the server's program loads.
        """
        folder = self._path.with_name("connections") / name
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return folder

    def load(self) -> dict[str, Connection]:
        """Return every connection by name.

        Raises:
            ConnectionSetupError: The file exists and cannot be understood.
        """
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            items = [Connection.model_validate(item) for item in raw["connections"]]
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            detail = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
            msg = f"Cannot read {self._path}: {detail}"
            raise ConnectionSetupError(msg) from exc
        return {item.name: item for item in items}

    def get(self, name: str) -> Connection:
        """Return the connection called *name*.

        Raises:
            ConnectionSetupError: There is none.
        """
        found = self.load().get(name)
        if found is None:
            msg = f"No connection named '{name}'."
            raise ConnectionSetupError(msg)
        return found

    def save(self, connection: Connection) -> None:
        """Add *connection*, or replace the one with its name."""
        self._write({**self.load(), connection.name: connection})

    def remove(self, name: str) -> None:
        """Forget a connection, its token and its browser sign-in.

        A service's shared sign-in goes too: GitHub's also opens pull requests.
        """
        connections = self.load()
        connection = connections.pop(name, None)
        if connection is None:
            msg = f"No connection named '{name}'."
            raise ConnectionSetupError(msg)
        self._write(connections)
        self.forget_sign_in(connection)
        if connection.catalog and connection.service.credential:
            self._credentials.delete(connection.service.credential)

    def forget_sign_in(self, connection: Connection) -> None:
        """Delete a connection's own token and its browser sign-in.

        A sign-in that another connection to the same address uses stays.
        """
        self._credentials.delete(_credential_name(connection.name))
        if connection.custom is not None and connection.custom.auth == "oauth":
            from agent_forge import mcp_oauth
            from agent_forge.connections.session import server_settings

            shared = any(
                other.service.url == connection.custom.url and other.service.auth == "oauth"
                for other in self.load().values()
                if other.name != connection.name
            )
            if not shared:
                mcp_oauth.logout(server_settings(connection, self))

    def _write(self, connections: dict[str, Connection]) -> None:
        folder = self._path.parent
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        body = {
            "connections": [
                connections[name].model_dump(exclude_defaults=True) for name in sorted(connections)
            ]
        }
        fd, tmp_name = tempfile.mkstemp(prefix=".conn-", dir=folder)  # created 0600
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(body, handle, indent=2)
                handle.write("\n")
            tmp.replace(self._path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def set_token(self, name: str, token: str) -> None:
        """Keep *token* for the connection called *name*, and for no other."""
        self._credentials.set(_credential_name(name), token)

    def save_token(self, connection: Connection, token: str) -> Callable[[], None]:
        """Keep the token the user gave for *connection*, and return a way to undo it.

        A catalog service with a shared credential, such as GitHub, keeps one
        sign-in for its agents' tools and for everything else that needs it.
        """
        own = _credential_name(connection.name)
        shared = connection.service.credential if connection.catalog else ""
        before = [(name, self._credentials.get(name)) for name in (own, shared) if name]

        def _undo() -> None:
            for name, record in before:
                if record is None:
                    self._credentials.delete(name)
                else:
                    self._credentials.set(
                        name,
                        record.token,
                        username=record.username,
                        host=record.host,
                        asks_each_time=record.asks_each_time,
                    )

        self._credentials.set(shared or own, token, asks_each_time=True)
        if shared:
            self._credentials.delete(own)  # an earlier token of its own would win
        return _undo

    def token(self, connection: Connection) -> tuple[str, str]:
        """Return a connection's token and where it came from.

        Its own token comes first, then the stored service credential that its
        catalog entry names. Both are empty when it has none.
        """
        own = self._credentials.get(_credential_name(connection.name))
        if own is not None:
            return own.token, "connection"
        shared = connection.service.credential
        if shared:
            token, source = resolve_service_token(shared, store=self._credentials)
            if token:
                return token, source
        return "", ""


def _credential_name(name: str) -> str:
    return f"connection.{name}"
