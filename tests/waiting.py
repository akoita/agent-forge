"""Wait in tests for something that happens in the background."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


def polling(timeout_seconds: float = 60.0) -> Iterator[None]:
    """Yield until *timeout_seconds* pass, for a loop that checks, breaks or sleeps.

    ``for _ in polling():`` waits by the clock. ``for _ in range(200):`` with a
    10 ms sleep gives up after about two seconds, which a busy CI runner can
    need for one git command. A loop that finds its condition stops at once, so
    the long limit costs nothing when the test passes.
    """
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        yield
