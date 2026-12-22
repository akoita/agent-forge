"""Remember the browsers that signed in to Studio, across restarts of the bridge.

A browser gets a random token in an ``HttpOnly`` cookie that only the
``/auth/session`` routes receive. This file keeps a keyed hash of it, never the
token. Each use replaces the token, so a copied one stops working once the
browser reconnects. A sign-in ends after :data:`IDLE_SECONDS` without use and
:data:`ABSOLUTE_SECONDS` in any case (ADR-056).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import stat
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

BROWSERS_FILE_ENV = "AGENT_FORGE_STUDIO_BROWSERS_FILE"
_DEFAULT_PATH = Path.home() / ".agent-forge" / "studio-browsers.json"

IDLE_SECONDS = 14 * 24 * 3600
"""A sign-in unused for this long ends."""

ABSOLUTE_SECONDS = 30 * 24 * 3600
"""A sign-in ends this long after it started, however often it is used."""

GRACE_SECONDS = 60
"""How long a replaced token still works, for tabs that reconnect together."""

MAX_BROWSERS = 20

_logger = logging.getLogger(__name__)


@dataclass
class _Record:
    id: str
    token_hash: str
    created_at: float
    last_used_at: float
    previous_hash: str = ""
    replaced_at: float = 0.0

    def seconds_left(self, now: float) -> float:
        return min(self.created_at + ABSOLUTE_SECONDS, self.last_used_at + IDLE_SECONDS) - now


@dataclass(frozen=True)
class BrowserSignIn:
    """A remembered browser. ``token`` is empty when its cookie must stay as it is."""

    id: str
    token: str = ""
    max_age: int = 0


def default_browsers_path() -> Path:
    """Return the file path, honouring ``AGENT_FORGE_STUDIO_BROWSERS_FILE``."""
    override = os.environ.get(BROWSERS_FILE_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_PATH


def _parse_record(raw: Any) -> _Record | None:
    if not isinstance(raw, dict):
        return None
    try:
        record = _Record(
            id=str(raw["id"]),
            token_hash=str(raw["token_hash"]),
            created_at=float(raw["created_at"]),
            last_used_at=float(raw["last_used_at"]),
            previous_hash=str(raw.get("previous_hash", "")),
            replaced_at=float(raw.get("replaced_at", 0.0)),
        )
    except (KeyError, TypeError, ValueError):
        return None
    times = (record.created_at, record.last_used_at, record.replaced_at)
    return record if all(map(math.isfinite, times)) else None


class BrowserSignInStore:
    """Remembered browsers in a small file that only the current user can read."""

    def __init__(self, path: str | Path | None = None, *, bridge_token: str = "") -> None:
        """Open the store.

        ``bridge_token`` is the token the user configured, if any. It keys the
        hashes, so changing it signs every remembered browser out.
        """
        self._path = Path(path) if path is not None else None
        self._key = bridge_token.encode("utf-8")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """The file in use (resolved on each call so the env override applies)."""
        return self._path or default_browsers_path()

    def remember(self) -> BrowserSignIn | None:
        """Remember a browser that just signed in; ``None`` when the file cannot be saved."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        record = _Record(secrets.token_hex(8), self._hash(token), now, now)
        with self._lock:
            records = [*self._read(now), record]
            records.sort(key=lambda item: item.last_used_at)
            if not self._write(records[-MAX_BROWSERS:]):
                return None
        return BrowserSignIn(record.id, token, int(record.seconds_left(now)))

    def renew(self, token: str | None) -> BrowserSignIn | None:
        """Accept a remembered browser's token and replace it; ``None`` when it is not valid."""
        if not token:
            return None
        presented = self._hash(token)
        now = time.time()
        with self._lock:
            records = self._read(now)
            for record in records:
                if hmac.compare_digest(record.token_hash, presented):
                    break
                if (
                    hmac.compare_digest(record.previous_hash, presented)
                    and 0 <= now - record.replaced_at < GRACE_SECONDS
                ):
                    # Another tab replaced the token a moment ago, and the
                    # browser already holds the new one.
                    return BrowserSignIn(record.id)
            else:
                return None
            fresh = secrets.token_urlsafe(32)
            record.previous_hash, record.replaced_at = record.token_hash, now
            record.token_hash, record.last_used_at = self._hash(fresh), now
            if not self._write(records):
                return BrowserSignIn(record.id)  # the old token stays valid
        return BrowserSignIn(record.id, fresh, int(record.seconds_left(now)))

    def is_active(self, browser_id: str) -> bool:
        """Whether *browser_id* is still remembered and not expired."""
        with self._lock:
            return any(record.id == browser_id for record in self._read(time.time()))

    def forget(self, browser_id: str) -> None:
        """End one browser's sign-in."""
        with self._lock:
            records = self._read(time.time())
            kept = [record for record in records if record.id != browser_id]
            if len(kept) != len(records):
                self._write(kept)

    def clear(self) -> None:
        """End every browser's sign-in."""
        with self._lock:
            self.path.unlink(missing_ok=True)

    def _hash(self, token: str) -> str:
        return hmac.new(self._key, token.encode("utf-8"), hashlib.sha256).hexdigest()

    def _read(self, now: float) -> list[_Record]:
        """Return the sign-ins that have not expired."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = data.get("browsers") if isinstance(data, dict) else None
        records = [_parse_record(row) for row in rows] if isinstance(rows, list) else []
        return [
            record
            for record in records
            # A start in the future (the clock moved back) would outlive the limit.
            if record is not None and record.created_at <= now and record.seconds_left(now) > 0
        ]

    def _write(self, records: list[_Record]) -> bool:
        path = self.path
        payload = json.dumps({"version": 1, "browsers": [asdict(r) for r in records]}, indent=2)
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # mkstemp creates the file with mode 0600.
            fd, tmp_name = tempfile.mkstemp(prefix=".studio-browsers-", dir=path.parent)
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
            _logger.warning("Studio cannot remember this browser: %s", exc)
            return False
        return True
