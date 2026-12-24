"""Private details of the user's computer in text that leaves it.

An agent sees local paths, the account name and sometimes a credential, and can
copy them into an issue or a comment. This check runs in code, before the user
is asked, so it does not depend on the model following an instruction.
"""

from __future__ import annotations

import getpass
import os
import re
import socket
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.auth import CredentialStore
from agent_forge.llm.base import Role
from agent_forge.observability.logger import SECRET_PATTERNS
from agent_forge.tools.base import ToolResult

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from agent_forge.llm.base import Message

DetailKind = Literal["credential", "possible_secret", "home", "project_folder", "account", "host"]

_LABELS: dict[DetailKind, str] = {
    "credential": "one of your saved keys or tokens",
    "possible_secret": "what looks like a secret",
    "home": "a home folder",
    "project_folder": "where the project is on your computer",
    "account": "your account name on this computer",
    "host": "this computer's name",
}
_REPLACEMENTS: dict[DetailKind, str] = {
    "credential": "[removed]",
    "possible_secret": "[removed]",
    "home": "~",
    "project_folder": ".",
    "account": "user",
    "host": "computer",
}
_NOT_SENT = "Not sent: the text holds private details of the user's computer"

# Names that say nothing about a person or their computer.
_COMMON_NAMES = frozenset(
    {
        *("root", "user", "username", "users", "you", "yourname", "me", "name", "admin"),
        *("administrator", "runner", "ubuntu", "debian", "docker", "node", "app", "dev", "test"),
        *(
            "agent",
            "default",
            "guest",
            "public",
            "shared",
            "localhost",
            "local",
            "computer",
            "host",
        ),
    }
)
_MIN_NAME = 3
_MIN_CREDENTIAL = 12
_CREDENTIAL_VARIABLE = re.compile(
    r"(?:^|_)(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PAT|CREDENTIALS?)$", re.IGNORECASE
)
_SECRET_SHAPES = [
    *SECRET_PATTERNS,
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bgh[ou]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{24,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"),
    re.compile(
        r"\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY)\s*=\s*['\"]?"
        r"(?=[^\s'\"`]*\d)[A-Za-z0-9+/_.\-]{8,}(?![\w(])",
        re.IGNORECASE,
    ),
]
# Another person's or machine's home folder, such as one in a pasted log.
_ANY_HOME = re.compile(
    r"(?<![\w.\-])(?:/home/(?P<linux>[A-Za-z_][\w.\-]*)(?=/)"
    r"|(?:/mnt/[a-z])?/Users/(?P<mac>[A-Za-z_][\w.\-]*)"
    r"|[A-Za-z]:[\\/]+Users[\\/]+(?P<windows>[A-Za-z_][\w.\-]*))"
)


@dataclass(frozen=True)
class PrivateDetail:
    """One private detail, as it stands in the text."""

    kind: DetailKind
    text: str

    @property
    def label(self) -> str:
        """What it is, in words for the user."""
        return _LABELS[self.kind]

    @property
    def is_secret(self) -> bool:
        """Whether the text itself must not be repeated."""
        return self.kind in ("credential", "possible_secret")

    def describe(self) -> str:
        """What it is and its text, without repeating a secret."""
        return self.label if self.is_secret else f"{self.label} ({self.text})"


def to_client(details: Iterable[PrivateDetail]) -> list[dict[str, str]]:
    """The details for an interface that marks them in the text."""
    return [{"label": item.label, "text": item.text} for item in details]


def _name(value: str) -> str:
    return value if len(value) >= _MIN_NAME and value.lower() not in _COMMON_NAMES else ""


@lru_cache(maxsize=1)
def _account() -> str:
    try:
        return _name(getpass.getuser())
    except (KeyError, OSError, ImportError):  # an account without a name
        return ""


@lru_cache(maxsize=1)
def _host() -> str:
    return _name(socket.gethostname().split(".")[0])


def _credentials() -> Iterator[str]:
    for name, value in os.environ.items():
        if _CREDENTIAL_VARIABLE.search(name):
            yield value.strip()
    for record in CredentialStore().list_records():
        yield record.token


def _folder(path: str | Path) -> str:
    """*path* as text to look for, or nothing when it says nothing private."""
    text = str(path).rstrip("/\\")
    return text if len(Path(text).parts) > 2 else ""


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _in_text(text: str, project_folder: str) -> Iterator[PrivateDetail]:
    for shape in _SECRET_SHAPES:
        for match in shape.finditer(text):
            yield PrivateDetail("possible_secret", match.group())
    homes = [_folder(Path.home())]
    for match in _ANY_HOME.finditer(text):
        name = next(filter(None, match.groups()), "")
        if name.lower() not in _COMMON_NAMES:
            homes.append(match.group())
    for home in dict.fromkeys(filter(None, homes)):
        if re.search(rf"{re.escape(home)}(?![\w.\-])", text):
            yield PrivateDetail("home", home)
    if (
        project_folder
        and project_folder in text
        and not any(home and project_folder.startswith(home) for home in homes)
    ):
        yield PrivateDetail("project_folder", project_folder)
    # `name/project` and `@name` are public names on a service, not the local account.
    if (account := _account()) and _name_pattern("account", account).search(text):
        yield PrivateDetail("account", account)
    if (host := _host()) and _name_pattern("host", host).search(text):
        yield PrivateDetail("host", host)


def _name_pattern(kind: DetailKind, name: str) -> re.Pattern[str]:
    before = r"(?<![\w/\\.\-])" if kind == "host" else r"(?<![\w/\\@.\-])"
    return re.compile(rf"{before}{re.escape(name)}(?!\.?\w|[/\\\-])", re.IGNORECASE)


def find_credentials(value: Any) -> list[PrivateDetail]:
    """Find the user's own keys and tokens in *value*, a tool's arguments or a text."""
    texts = list(_strings(value))
    known = {item for item in _credentials() if len(item) >= _MIN_CREDENTIAL}
    return [
        PrivateDetail("credential", item)
        for item in sorted(known)
        if any(item in text for text in texts)
    ]


def find_private_details(
    value: Any, *, project_folder: str | Path | None = None
) -> list[PrivateDetail]:
    """Find private details in *value*, a tool's arguments or a text.

    Args:
        value: What would leave the computer. Lists and dicts are read in full.
        project_folder: The project's folder on this computer.

    Returns:
        Each detail once, the user's own credentials first.
    """
    folder = _folder(project_folder) if project_folder else ""
    found = find_credentials(value)
    for text in _strings(value):
        found.extend(_in_text(text, folder))
    return list(dict.fromkeys(found))


def without_private_details(text: str, *, project_folder: str | Path | None = None) -> str:
    """Return *text* with each private detail replaced by a neutral word.

    For text that Agent Forge composes itself, where no model can rewrite it.
    """
    details = find_private_details(text, project_folder=project_folder)
    for detail in sorted(details, key=lambda item: len(item.text), reverse=True):
        replacement = _REPLACEMENTS[detail.kind]
        if detail.kind in ("account", "host"):
            text = _name_pattern(detail.kind, detail.text).sub(replacement, text)
        else:
            text = text.replace(detail.text, replacement)
    return text


def screen_outgoing(
    tool: object,
    arguments: dict[str, Any],
    messages: Sequence[Message],
    *,
    person_sees_it: bool,
) -> ToolResult | None:
    """Stop a call that would send private details, before anyone is asked.

    The user's own credentials never leave. Any other detail comes back to the
    agent once, to rewrite the text. If the agent sends it again, the call goes
    on to the user, whose request names each detail. With nobody to look, it
    stays refused.

    Args:
        tool: The tool about to run. Only tools that send text outside are checked.
        arguments: What the tool would send.
        messages: The conversation, to know what the agent was already told.
        person_sees_it: Whether a person decides on this call after this check.

    Returns:
        The refusal for the agent, or ``None`` when the call may go on.
    """
    if getattr(tool, "sends_text_outside", False) is not True:
        return None
    if find_credentials(arguments):
        return _not_sent(
            "It contains one of the user's saved keys or tokens. Take it out. "
            "It cannot be sent, even with approval."
        )
    if getattr(tool, "side_effecting", True) is not True:
        return None
    details = find_private_details(arguments, project_folder=getattr(tool, "project_folder", None))
    if not details:
        return None
    named = list(dict.fromkeys(item.describe() for item in details))
    if person_sees_it and _already_told(messages, named):
        return None
    advice = "Write paths relative to the project, and use neutral names and placeholder values."
    if person_sees_it:
        advice += (
            " A traceback, log or command the user pasted is no exception: shorten its paths "
            "too. Send the same text again only if the user said to keep these exact details: "
            "they then see each one marked and decide."
        )
    return _not_sent(f"It contains {'; '.join(named)}. {advice}")


def _not_sent(reason: str) -> ToolResult:
    return ToolResult(
        output="",
        error=f"{_NOT_SENT}. {reason}",
        exit_code=1,
        metadata={"private_details": True},
    )


def _already_told(messages: Sequence[Message], named: Iterable[str]) -> bool:
    told = "\n".join(
        str(message.content)
        for message in messages
        if message.role == Role.TOOL and _NOT_SENT in str(message.content)
    )
    return all(item in told for item in named)
