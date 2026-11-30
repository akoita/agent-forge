"""Shared retry handling for streamed provider requests."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agent_forge.llm.errors import (
    LLMRateLimitError,
    LLMResponseError,
    is_quota_exhausted,
    retries_exhausted_message,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx


async def retry_stream_error(
    response: httpx.Response,
    *,
    provider: str,
    attempt: int,
    max_retries: int,
    retryable: set[int],
    compute_delay: Callable[[int, httpx.Response], float],
    check_status: Callable[[httpx.Response], None],
    logger: Any,
) -> None:
    """Handle an HTTP error status on a streamed request.

    Reads the unread streamed body so errors carry the provider's detail. For a
    retryable status with retries left, it waits and returns so the caller can
    retry. Otherwise it raises.

    Args:
        response: The streamed response with an error status.
        provider: Display name, for example ``"Gemini"``.
        attempt: Zero-based attempt number.
        max_retries: Retries allowed.
        retryable: Status codes worth retrying.
        compute_delay: Backoff for ``(attempt, response)``.
        check_status: Provider check that raises the specific error.
        logger: Provider logger.

    Raises:
        LLMRateLimitError: On HTTP 429 once retries are exhausted.
        LLMResponseError: On other errors.
    """
    await response.aread()
    status = response.status_code
    if status in retryable:
        if attempt < max_retries and not is_quota_exhausted(response):
            delay = compute_delay(attempt, response)
            logger.warning(
                f"{provider.lower()}_retryable_error",
                status_code=status,
                delay=round(delay, 1),
                attempt=attempt + 1,
                max_retries=max_retries,
            )
            await asyncio.sleep(delay)
            return
        message = retries_exhausted_message(provider, response, max_retries)
        if status == 429:
            raise LLMRateLimitError(message)
        raise LLMResponseError(message)
    check_status(response)
    raise LLMResponseError(f"{provider} API error (HTTP {status})")
