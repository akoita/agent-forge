"""Provider API keys: environment variables first, then a local 0600 key file.

Studio and the CLI resolve a provider key through :func:`resolve_api_key`.
An environment variable always wins, so operators keep full control; a key
saved from Studio fills in only when the variable is unset or empty.

The key file is JSON at ``~/.agent-forge/credentials.json`` (override with
``AGENT_FORGE_CREDENTIALS_FILE``). It is written atomically with mode ``0600``
inside a ``0700`` folder, keyed by the environment variable a provider reads
(``ANTHROPIC_API_KEY`` and so on). Sandboxes never mount ``~/.agent-forge``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CREDENTIALS_FILE_ENV = "AGENT_FORGE_CREDENTIALS_FILE"
_DEFAULT_CREDENTIALS_PATH = Path.home() / ".agent-forge" / "credentials.json"
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
MAX_KEY_LENGTH = 1024
KeySource = Literal["env", "stored", ""]


@dataclass(frozen=True)
class KeyPage:
    """Where a company hands out API keys, and what to know first."""

    url: str
    note: str = ""


KEY_PAGES: dict[str, KeyPage] = {
    "gemini": KeyPage(
        "https://aistudio.google.com/apikey", "A free one works, with a daily limit."
    ),
    "anthropic": KeyPage("https://platform.claude.com"),
    "openai": KeyPage("https://platform.openai.com/api-keys"),
    "mistral": KeyPage("https://console.mistral.ai/api-keys"),
    "deepseek": KeyPage("https://platform.deepseek.com/api_keys"),
    "moonshot": KeyPage("https://platform.kimi.ai"),
    "openrouter": KeyPage("https://openrouter.ai/keys"),
}
"""Key pages by provider, for every interface that asks for a key."""


class CredentialError(ValueError):
    """Raised for an invalid key name or value. Never carries the key itself."""


def default_credentials_path() -> Path:
    """Return the key file path, honouring ``AGENT_FORGE_CREDENTIALS_FILE``."""
    override = os.environ.get(CREDENTIALS_FILE_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_CREDENTIALS_PATH


def mask_key(value: str) -> str:
    """Return the last four characters of *value* for display, or ``""`` for short keys."""
    return value[-4:] if len(value) >= 12 else ""


def validate_env_name(env_name: str) -> str:
    """Return *env_name* if it looks like an environment variable name."""
    if not _ENV_NAME_RE.match(env_name):
        raise CredentialError("Key name must be an upper-case environment variable name.")
    return env_name


def normalize_key(value: str) -> str:
    """Strip surrounding whitespace and reject empty, oversized or multi-line keys."""
    cleaned = value.strip()
    if not cleaned:
        raise CredentialError("The key is empty.")
    if len(cleaned) > MAX_KEY_LENGTH:
        raise CredentialError(f"The key is longer than {MAX_KEY_LENGTH} characters.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise CredentialError("The key contains spaces or control characters.")
    return cleaned


class CredentialStore:
    """A small JSON key file that only the current user can read."""

    def __init__(self, path: str | Path | None = None) -> None:
        """Create a store at *path* (default: :func:`default_credentials_path`)."""
        self._path = Path(path).expanduser() if path is not None else None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """The key file this store reads and writes."""
        return self._path if self._path is not None else default_credentials_path()

    def _read(self) -> dict[str, str]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(keys, dict):
            return {}
        return {k: v for k, v in keys.items() if isinstance(k, str) and isinstance(v, str) and v}

    def _write(self, keys: dict[str, str]) -> None:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(path.parent, 0o700)
        payload = json.dumps({"version": 1, "keys": keys}, indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".credentials-", dir=path.parent)
        try:
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise

    def get(self, env_name: str) -> str:
        """Return the stored key for *env_name*, or ``""``."""
        return self._read().get(env_name, "")

    def names(self) -> set[str]:
        """Return the environment variable names that have a stored key."""
        return set(self._read())

    def set(self, env_name: str, value: str) -> str:
        """Store *value* under *env_name* and return the normalized key."""
        validate_env_name(env_name)
        cleaned = normalize_key(value)
        with self._lock:
            keys = self._read()
            keys[env_name] = cleaned
            self._write(keys)
        return cleaned

    def delete(self, env_name: str) -> bool:
        """Remove the stored key for *env_name*; return whether one existed."""
        with self._lock:
            keys = self._read()
            if env_name not in keys:
                return False
            del keys[env_name]
            self._write(keys)
        return True


@dataclass(frozen=True)
class ResolvedKey:
    """A key and where it came from. ``source`` is ``""`` when none is available."""

    value: str
    source: KeySource


def resolve_api_key(env_name: str, store: CredentialStore | None = None) -> ResolvedKey:
    """Return the key for *env_name*: the environment variable first, then the key file."""
    if not env_name:
        return ResolvedKey("", "")
    from_env = os.environ.get(env_name, "").strip()
    if from_env:
        return ResolvedKey(from_env, "env")
    stored = (store or CredentialStore()).get(env_name)
    if stored:
        return ResolvedKey(stored, "stored")
    return ResolvedKey("", "")


def missing_key_message(provider_name: str, env_name: str) -> str:
    """Explain how to supply a missing key, without naming any key value."""
    return (
        f"No API key for provider '{provider_name}'. Add one in Studio (API keys) "
        f"or set the {env_name} environment variable."
    )


ANY_KEY = (
    f"GEMINI_API_KEY (free at {KEY_PAGES['gemini'].url}), ANTHROPIC_API_KEY, "
    "OPENAI_API_KEY, MISTRAL_API_KEY, "
    "DEEPSEEK_API_KEY, MOONSHOT_API_KEY or OPENROUTER_API_KEY"
)
"""The keys any one of which is enough, for messages."""


def missing_key_help(provider_name: str, env_name: str) -> str:
    """:func:`missing_key_message` for a program, with the other ways to go on."""
    return (
        f"{missing_key_message(provider_name, env_name)} When you name no provider, any one of "
        f"these keys is enough: {ANY_KEY}. Run `agent-forge doctor` to check the whole setup."
    )
