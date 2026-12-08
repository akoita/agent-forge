"""Shared retry handling for streamed provider requests."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import httpx

from agent_forge.llm.errors import (
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    connection_error_message,
    is_quota_exhausted,
    retries_exhausted_message,
)

if TYPE_CHECKING:
    from collections.abc import Callable

#: Seconds to wait for a TCP/TLS connection. A provider that cannot be reached
#: should fail in seconds, not after the full response timeout.
CONNECT_TIMEOUT_SECONDS = 15.0
#: Extra attempts after a connection failure. Kept low: a short network blip
#: recovers within seconds, and a dead network should not keep the user waiting.
CONNECT_RETRIES = 2
CONNECT_RETRY_DELAY_SECONDS = 1.0

_SLOW_RESPONSE_ERRORS = (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout)


def request_timeout(seconds: float) -> httpx.Timeout:
    """Return an ``httpx`` timeout that waits ``seconds`` for a response but connects quickly."""
    return httpx.Timeout(seconds, connect=min(CONNECT_TIMEOUT_SECONDS, seconds))


def is_connection_error(exc: BaseException) -> bool:
    """Return True when ``exc`` means the provider could not be reached.

    Covers refused, reset or dropped connections, DNS failures, proxy errors and
    connect timeouts. A slow response (read, write or pool timeout) is not a
    connection error: the provider is reachable but busy.
    """
    return isinstance(exc, httpx.TransportError) and not isinstance(exc, _SLOW_RESPONSE_ERRORS)


async def post_reaching_provider(
    client: httpx.AsyncClient,
    url: str,
    *,
    provider: str,
    base_url: str,
    logger: Any,
    **kwargs: Any,
) -> httpx.Response:
    """POST, retrying briefly when the provider cannot be reached.

    Status-code and timeout retries stay with the caller. This only covers
    connection failures, so a dead network fails in seconds with a clear error.

    Args:
        client: The adapter's HTTP client.
        url: Request path.
        provider: Display name, for messages and logs.
        base_url: The endpoint, for the error message.
        logger: Structured logger of the adapter.
        **kwargs: Passed to ``client.post``.

    Raises:
        LLMConnectionError: The provider stayed unreachable after the retries.
    """
    attempt = 0
    while True:
        try:
            return await client.post(url, **kwargs)
        except httpx.TransportError as exc:
            if not is_connection_error(exc):
                raise
            if attempt >= CONNECT_RETRIES:
                raise LLMConnectionError(connection_error_message(provider, base_url, exc)) from exc
            attempt += 1
            logger.warning(
                "provider_connection_failed",
                provider=provider,
                error=str(exc) or type(exc).__name__,
                attempt=attempt,
                max_retries=CONNECT_RETRIES,
            )
            await asyncio.sleep(CONNECT_RETRY_DELAY_SECONDS * attempt)


def raise_stream_transport_error(
    exc: httpx.TransportError, *, provider: str, base_url: str, timeout_seconds: float
) -> None:
    """Translate a transport error on a streamed request; always raises.

    A dropped stream is not retried: deltas may already be on screen.
    """
    if is_connection_error(exc):
        raise LLMConnectionError(connection_error_message(provider, base_url, exc)) from exc
    raise LLMTimeoutError(
        f"{provider} streaming request timed out after {timeout_seconds}s"
    ) from exc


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
