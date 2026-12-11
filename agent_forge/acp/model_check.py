"""Check that a session's model answers before the first prompt (#327).

A missing key is reported without a request. Otherwise one minimal
completion (16 output tokens at most) proves the key, the model id and the quota.
Successful checks are cached so reopening a conversation costs nothing.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agent_forge.acp.error_catalog import describe_error
from agent_forge.llm.base import LLMConfig, Message, Role

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.config import ForgeConfig
    from agent_forge.llm.base import LLMProvider

#: ACP extension request: ``{"sessionId"}`` -> :func:`check_model` result.
CHECK_MODEL_METHOD = "_agentforge/check_model"

_OK_TTL_SECONDS = 30 * 60
_TIMEOUT_SECONDS = 20


class ModelCheckCache:
    """Remembers models that answered, per provider and key."""

    def __init__(self, ttl_seconds: float = _OK_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._ok: dict[tuple[str, str, int], float] = {}

    def is_fresh(self, key: tuple[str, str, int]) -> bool:
        """Return whether *key* answered within the TTL."""
        stamp = self._ok.get(key)
        return stamp is not None and time.monotonic() - stamp < self._ttl

    def mark_ok(self, key: tuple[str, str, int]) -> None:
        """Record that *key* answered now."""
        self._ok[key] = time.monotonic()


def _missing_key(cfg: ForgeConfig, provider: str, api_key: str) -> str | None:
    """Return the missing-key message when the provider needs a key that is not set."""
    from agent_forge.llm.credentials import missing_key_message
    from agent_forge.llm.qualification import is_api_key_required

    provider_cfg = cfg.providers.get(provider)
    env_name = provider_cfg.api_key_env if provider_cfg is not None else ""
    base_url = provider_cfg.base_url if provider_cfg is not None else ""
    if api_key or not is_api_key_required(cfg, provider, base_url=base_url):
        return None
    return missing_key_message(provider, env_name)


def _result(provider: str, model: str, error: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"provider": provider, "model": model, "status": "ok"}
    if error is not None:
        out["status"] = "error"
        out["error"] = error
    return out


async def check_model(
    cfg: ForgeConfig,
    provider: str,
    model: str,
    *,
    cache: ModelCheckCache,
    provider_factory: Callable[[str, str], LLMProvider] | None = None,
) -> dict[str, Any]:
    """Check that *model* on *provider* answers a minimal request.

    Args:
        cfg: The resolved configuration.
        provider: Provider name, as in ``[providers.<name>]``.
        model: Model id to call.
        cache: Successful checks, so repeats do not call the model.
        provider_factory: Test hook that builds the provider instead of the factory.

    Returns:
        ``{"provider", "model", "status": "ok" | "error", "error"?}`` where ``error``
        is the error card from :func:`describe_error`.
    """
    from agent_forge.llm.credentials import resolve_api_key

    provider_cfg = cfg.providers.get(provider)
    env_name = provider_cfg.api_key_env if provider_cfg is not None else ""
    api_key = resolve_api_key(env_name).value if env_name else ""
    missing = _missing_key(cfg, provider, api_key) if provider_factory is None else None
    if missing is not None:
        return _result(provider, model, describe_error(missing).to_meta())

    key = (provider, model, hash(api_key))
    if cache.is_fresh(key):
        return _result(provider, model)

    llm: LLMProvider | None = None
    try:
        if provider_factory is not None:
            llm = provider_factory(provider, api_key)
        else:
            from agent_forge.llm.factory import create_provider, provider_kwargs_from_settings

            kwargs = provider_kwargs_from_settings(provider, provider_cfg)
            llm = create_provider(provider, api_key, **kwargs)
        await llm.complete(
            [Message(role=Role.USER, content="Reply with OK.")],
            config=LLMConfig(
                model=model,
                max_tokens=16,
                timeout_seconds=_TIMEOUT_SECONDS,
                max_retries=0,
            ),
        )
    except Exception as exc:  # noqa: BLE001 - every failure becomes an error card
        info = describe_error(str(exc), error_type=type(exc).__name__)
        if info.code == "unknown":
            # No turn ran yet: say the check failed, not "the turn failed" (#560).
            info = replace(
                info,
                title=f"{model} did not answer the check",
                cause="Studio sent the model one short request before your first prompt, "
                "and it failed. Details has the provider's reply.",
            )
        return _result(provider, model, info.to_meta())
    finally:
        if llm is not None:
            await llm.close()
    cache.mark_ok(key)
    return _result(provider, model)
