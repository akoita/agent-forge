"""People who may join a bridge's sessions, their roles, and what a role allows (RFC-018).

The owner invites a person with a single-use token. Redeeming it creates the
person and gives their browser a secret of its own. The file keeps hashes
only, never an invite token or a person's secret.

:func:`authorize` is the one place that says what a role may do. Every
interface asks it; none decides by itself (ADR-063).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal, get_args

from agent_forge.agent.permission_levels import DEFAULT_PERMISSION_LEVEL, normalize_level

PEOPLE_FILE_ENV = "AGENT_FORGE_PEOPLE_FILE"
_DEFAULT_PATH = Path.home() / ".agent-forge" / "people.json"

Role = Literal["owner", "collaborator", "viewer"]
ROLES: tuple[str, ...] = get_args(Role)
INVITABLE_ROLES: tuple[str, ...] = ("collaborator", "viewer")

Action = Literal["view", "stop", "drive", "terminal", "admin"]
"""What a request does, from the least to the most a role must allow.

- ``view``: read a session, its files and its changes.
- ``stop``: stop a running turn.
- ``drive``: send prompts, take over, answer the agent, change the session and its files.
- ``terminal``: open a shell on the host.
- ``admin``: start sessions, open folders, change keys, connections, settings and people.
"""

_ALLOWED: dict[str, frozenset[str]] = {
    "owner": frozenset(get_args(Action)),
    "collaborator": frozenset({"view", "stop", "drive"}),
    "viewer": frozenset({"view", "stop"}),
}

DEFAULT_INVITE_SECONDS = 7 * 24 * 3600
MAX_PEOPLE = 50
MAX_NAME_LENGTH = 60


class Revoked(Exception):  # noqa: N818 - a state, not an error to fix
    """The person behind a connection was removed, or sharing was turned off."""


class PeopleError(ValueError):
    """An invite or a person could not be made, found or used."""


@dataclass(frozen=True)
class Person:
    """Someone the owner let in.

    Attributes:
        id: Stable id, used in logs and records.
        name: Shown to the others; may be a GitHub login.
        role: ``collaborator`` or ``viewer``. The owner is not a record.
        ceiling: Highest access level (RFC-008) this person's approvals reach.
    """

    id: str
    name: str
    role: str
    ceiling: str = DEFAULT_PERMISSION_LEVEL


@dataclass(frozen=True)
class Invite:
    """An invitation nobody redeemed yet. ``token`` is set only when it is made."""

    id: str
    name: str
    role: str
    ceiling: str
    expires_at: float
    token: str = ""


def authorize(person: Person | None, action: str, *, viewer_can_stop: bool = True) -> bool:
    """Return True when *person* may do *action*.

    Args:
        person: Who asks. ``None`` is the owner, who holds the bridge's own token.
        action: One of :data:`Action`. An unknown action is refused for everyone
            but the owner.
        viewer_can_stop: The owner's choice on whether a viewer may stop a turn.
    """
    if person is None:
        return True
    if action == "stop" and person.role == "viewer":
        return viewer_can_stop
    return action in _ALLOWED.get(person.role, frozenset())


def default_people_path() -> Path:
    """Return the file path, honouring ``AGENT_FORGE_PEOPLE_FILE``."""
    override = os.environ.get(PEOPLE_FILE_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_PATH


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _clean_name(name: str) -> str:
    cleaned = " ".join(str(name).split())
    if not cleaned or len(cleaned) > MAX_NAME_LENGTH or not cleaned.isprintable():
        msg = f"A name needs 1 to {MAX_NAME_LENGTH} printable characters"
        raise PeopleError(msg)
    return cleaned


class PeopleStore:
    """Invites and people in a small file that only the current user can read.

    The file is read on every call, so an invite made in a terminal works in a
    bridge that is already running, and removing a person takes effect at once.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """The file in use (resolved on each call so the env override applies)."""
        return self._path or default_people_path()

    def invite(
        self,
        name: str,
        role: str,
        *,
        ceiling: str = DEFAULT_PERMISSION_LEVEL,
        expires_in: float = DEFAULT_INVITE_SECONDS,
    ) -> Invite:
        """Make a single-use invite and return it with its token, shown once.

        Raises:
            PeopleError: For an unknown role or level, a bad name, or a full store.
        """
        if role not in INVITABLE_ROLES:
            msg = f"Unknown role {role!r}; use {' or '.join(INVITABLE_ROLES)}"
            raise PeopleError(msg)
        try:
            level = normalize_level(ceiling)
        except ValueError as exc:
            raise PeopleError(str(exc)) from exc
        if expires_in <= 0:
            msg = "An invite must expire in the future"
            raise PeopleError(msg)
        token = secrets.token_urlsafe(32)
        invite = Invite(
            id=secrets.token_hex(6),
            name=_clean_name(name),
            role=role,
            ceiling=level,
            expires_at=time.time() + expires_in,
        )
        with self._lock:
            data = self._read()
            invites = [row for row in data["invites"] if row["expires_at"] > time.time()]
            if len(invites) + len(data["people"]) >= MAX_PEOPLE:
                msg = f"At most {MAX_PEOPLE} people and open invites; remove one first"
                raise PeopleError(msg)
            invites.append({**asdict(invite), "token": "", "token_hash": _hash(token)})
            data["invites"] = invites
            self._write(data)
        return replace(invite, token=token)

    def redeem(self, token: str) -> tuple[Person, str]:
        """Turn an invite into a person; return the person and their browser's secret.

        The invite is used up. The secret is shown once and only its hash is kept.

        Raises:
            PeopleError: When the token matches no open invite.
        """
        presented = _hash(token or "")
        now = time.time()
        with self._lock:
            data = self._read()
            match = next(
                (
                    row
                    for row in data["invites"]
                    if hmac.compare_digest(str(row.get("token_hash", "")), presented)
                ),
                None,
            )
            if match is None or float(match["expires_at"]) <= now:
                msg = "This invite is not valid. It was used already, removed, or it expired."
                raise PeopleError(msg)
            secret = secrets.token_urlsafe(32)
            person = Person(
                id=secrets.token_hex(6),
                name=str(match["name"]),
                role=str(match["role"]),
                ceiling=str(match["ceiling"]),
            )
            data["invites"] = [row for row in data["invites"] if row is not match]
            data["people"].append(
                {**asdict(person), "secret_hash": _hash(secret), "joined_at": now}
            )
            self._write(data)
        return person, secret

    def by_secret(self, secret: str | None) -> Person | None:
        """Return the person whose browser holds *secret*, if they are still let in."""
        if not secret:
            return None
        presented = _hash(secret)
        with self._lock:
            rows = self._read()["people"]
        for row in rows:
            if hmac.compare_digest(str(row.get("secret_hash", "")), presented):
                return _person(row)
        return None

    def get(self, person_id: str) -> Person | None:
        """Return the person with *person_id*, if they are still let in."""
        with self._lock:
            rows = self._read()["people"]
        return next((_person(row) for row in rows if row.get("id") == person_id), None)

    def people(self) -> list[Person]:
        """Return everyone let in."""
        with self._lock:
            return [_person(row) for row in self._read()["people"]]

    def open_invites(self) -> list[Invite]:
        """Return the invites nobody redeemed yet, without their tokens."""
        now = time.time()
        with self._lock:
            rows = self._read()["invites"]
        return [
            Invite(
                id=str(row["id"]),
                name=str(row["name"]),
                role=str(row["role"]),
                ceiling=str(row["ceiling"]),
                expires_at=float(row["expires_at"]),
            )
            for row in rows
            if float(row["expires_at"]) > now
        ]

    def remove(self, ident: str) -> bool:
        """Remove a person or an open invite by id or name; return False when none matched."""
        with self._lock:
            data = self._read()
            before = len(data["people"]) + len(data["invites"])
            for key in ("people", "invites"):
                data[key] = [
                    row for row in data[key] if ident not in (row.get("id"), row.get("name"))
                ]
            if len(data["people"]) + len(data["invites"]) == before:
                return False
            self._write(data)
        return True

    def _read(self) -> dict[str, list[dict[str, Any]]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        data: dict[str, list[dict[str, Any]]] = {"people": [], "invites": []}
        for key in data:
            rows = raw.get(key) if isinstance(raw, dict) else None
            data[key] = [row for row in rows or [] if _valid(row, key)]
        return data

    def _write(self, data: dict[str, list[dict[str, Any]]]) -> None:
        path = self.path
        payload = json.dumps({"version": 1, **data}, indent=2)
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # mkstemp creates the file with mode 0600.
            fd, tmp_name = tempfile.mkstemp(prefix=".people-", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                os.chmod(tmp_name, stat.S_IRUSR | stat.S_IWUSR)
                os.replace(tmp_name, path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
        except OSError as exc:
            msg = f"Cannot save {path}: {exc}"
            raise PeopleError(msg) from exc


def _valid(row: Any, key: str) -> bool:
    """Return True for a row with the fields its list needs; a damaged row lets nobody in."""
    if not isinstance(row, dict):
        return False
    needed = ("id", "name", "role", "ceiling", "secret_hash" if key == "people" else "token_hash")
    if not all(isinstance(row.get(field), str) and row[field] for field in needed):
        return False
    if row["role"] not in INVITABLE_ROLES:
        return False
    return key == "people" or isinstance(row.get("expires_at"), int | float)


def _person(row: dict[str, Any]) -> Person:
    return Person(id=row["id"], name=row["name"], role=row["role"], ceiling=row["ceiling"])
