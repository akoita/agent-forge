"""Check that a provider API key works with one cheap, read-only request.

Each check lists models (or, for OpenRouter, reads the key's own record). No
tokens are generated, so a check costs nothing. Keys travel only in request
headers, never in URLs, and no result message ever contains the key.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from agent_forge.llm.errors import provider_error_detail

_DEFAULT_BASE_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com",
    "mistral": "https://api.mistral.ai/v1",
    "moonshot": "https://api.moonshot.ai/v1",
}
_ANTHROPIC_VERSION = "2023-06-01"
_TIMEOUT_SECONDS = 15.0
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_BAD_REQUEST = 400
_HTTP_TOO_MANY = 429


@dataclass(frozen=True)
class KeyCheckResult:
    """Outcome of a key check. ``message`` is safe to show and never holds the key.

    ``rejected`` is true only when the provider positively refused the key, as
    opposed to a network error or an outage.
    """

    ok: bool
    message: str
    rejected: bool = False


def supports_key_check(provider_name: str, base_url: str = "") -> bool:
    """Return whether :func:`check_api_key` knows how to test *provider_name*."""
    return provider_name in _DEFAULT_BASE_URLS or (
        provider_name == "openai-compatible" and bool(base_url.strip())
    )


def _request_for(provider_name: str, api_key: str, base_url: str) -> tuple[str, dict[str, str]]:
    base = (base_url.strip() or _DEFAULT_BASE_URLS.get(provider_name, "")).rstrip("/")
    if provider_name == "anthropic":
        return f"{base}/models?limit=1", {
            "x-api-key": api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }
    if provider_name == "gemini":
        return f"{base}/v1beta/models?pageSize=1", {"x-goog-api-key": api_key}
    if provider_name == "openrouter":
        return f"{base}/key", {"Authorization": f"Bearer {api_key}"}
    return f"{base}/models", {"Authorization": f"Bearer {api_key}"}


def _describe_status(
    provider_name: str, status: int, detail: str = "", api_key: str = ""
) -> KeyCheckResult:
    if api_key and detail:
        detail = detail.replace(api_key, "***")
    said = f": {detail.rstrip('.')}" if detail else ""
    if status < _HTTP_BAD_REQUEST:
        return KeyCheckResult(True, f"{provider_name} accepted the key.")
    if status == _HTTP_UNAUTHORIZED or (provider_name == "gemini" and status == _HTTP_BAD_REQUEST):
        return KeyCheckResult(
            False, f"{provider_name} rejected the key (HTTP {status}){said}.", rejected=True
        )
    if status == _HTTP_FORBIDDEN:
        # A network policy, region rule or missing key permission answers 403 to a
        # valid key, so the key is kept and the provider's own words explain (#710).
        return KeyCheckResult(
            False,
            f"{provider_name} refused the request (HTTP 403){said}. The key may still "
            "be valid: a network policy, region or key permission can cause this.",
        )
    if status == _HTTP_TOO_MANY:
        # The key authenticated; the account is just out of quota or rate-limited.
        return KeyCheckResult(True, f"{provider_name} accepted the key but is rate-limiting it.")
    return KeyCheckResult(False, f"{provider_name} answered HTTP {status}; try again later.")


async def check_api_key(
    provider_name: str,
    api_key: str,
    *,
    base_url: str = "",
    client: httpx.AsyncClient | None = None,
) -> KeyCheckResult:
    """Send one read-only request to *provider_name* and report whether *api_key* works."""
    if not supports_key_check(provider_name, base_url):
        return KeyCheckResult(False, f"Studio cannot test keys for '{provider_name}'.")
    if not api_key:
        return KeyCheckResult(False, "No key to test.")
    url, headers = _request_for(provider_name, api_key, base_url)
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=_TIMEOUT_SECONDS)
    try:
        resp = await http.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return KeyCheckResult(False, f"Could not reach {provider_name} ({type(exc).__name__}).")
    finally:
        if owns_client:
            await http.aclose()
    detail = provider_error_detail(resp) if resp.status_code >= _HTTP_BAD_REQUEST else ""
    return _describe_status(provider_name, resp.status_code, detail, api_key)
