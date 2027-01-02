"""Studio routes to view, test, save and remove provider API keys.

Keys are saved server-side in the local key file (see
:mod:`agent_forge.llm.credentials`); the browser never stores them. Responses
only say whether a key is set, where it comes from, and its last four
characters. Every write needs the session cookie plus the CSRF header.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from agent_forge.llm.credentials import (
    KEY_PAGES,
    CredentialError,
    CredentialStore,
    mask_key,
    normalize_key,
    resolve_api_key,
)
from agent_forge.llm.key_check import KeyCheckResult, check_api_key, supports_key_check

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI

    from agent_forge.acp.ws_transport import ACPTransportAuth
    from agent_forge.config import ForgeConfig, ProviderSettings

    KeyChecker = Callable[[str, str, str], Awaitable[KeyCheckResult]]


class ProviderKeyBody(BaseModel):
    """Names the provider a test or remove request applies to."""

    provider: str = Field(min_length=1, max_length=64)


class SaveProviderKeyBody(BaseModel):
    """A key to save. ``verify`` tests it first and refuses one the provider rejects."""

    provider: str = Field(min_length=1, max_length=64)
    # No length constraint here: a FastAPI validation error would echo the
    # submitted value back. ``normalize_key`` enforces the limits instead.
    key: str
    verify: bool = True


async def _default_checker(provider: str, api_key: str, base_url: str) -> KeyCheckResult:
    return await check_api_key(provider, api_key, base_url=base_url)


def _keyed_providers(cfg: ForgeConfig) -> dict[str, ProviderSettings]:
    return {name: p for name, p in cfg.providers.items() if p.api_key_env}


def _provider_status(
    name: str, settings: ProviderSettings, store: CredentialStore
) -> dict[str, Any]:
    env_name = settings.api_key_env
    resolved = resolve_api_key(env_name, store)
    stored = store.get(env_name)
    # A provider pointed at another address hands out its keys somewhere else.
    page = None if settings.base_url and name != "openrouter" else KEY_PAGES.get(name)
    return {
        "provider": name,
        "envVar": env_name,
        "source": resolved.source or None,
        "last4": mask_key(resolved.value) if resolved.value else None,
        "hasStoredKey": bool(stored),
        "storedLast4": mask_key(stored) if stored else None,
        "canTest": supports_key_check(name, settings.base_url),
        "keyUrl": page.url if page else "",
        "keyNote": page.note if page else "",
    }


class ProviderKeyService:
    """Provider key operations behind the Studio routes; raises ``HTTPException``."""

    def __init__(
        self,
        *,
        config_loader: Callable[[], ForgeConfig],
        store: CredentialStore,
        checker: KeyChecker | None = None,
    ) -> None:
        """Bind the provider list, the key file and the key checker."""
        self._config_loader = config_loader
        self._store = store
        self.checker: KeyChecker = checker or _default_checker

    def _lookup(self, provider: str) -> ProviderSettings:
        settings = _keyed_providers(self._config_loader()).get(provider)
        if settings is None:
            raise HTTPException(status_code=404, detail=f"Unknown provider '{provider}'")
        return settings

    def _status(self, provider: str, settings: ProviderSettings) -> dict[str, Any]:
        return _provider_status(provider, settings, self._store)

    def list(self) -> dict[str, Any]:
        """Return every provider that reads a key, with masked status."""
        providers = _keyed_providers(self._config_loader())
        return {
            "providers": [self._status(name, cfg) for name, cfg in providers.items()],
            "storePath": str(self._store.path),
        }

    async def save(self, body: SaveProviderKeyBody) -> dict[str, Any]:
        """Normalize, optionally verify, then write the key to the key file."""
        settings = self._lookup(body.provider)
        try:
            key = normalize_key(body.key)
        except CredentialError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        check: KeyCheckResult | None = None
        if body.verify and supports_key_check(body.provider, settings.base_url):
            check = await self.checker(body.provider, key, settings.base_url)
            if check.rejected:
                raise HTTPException(status_code=400, detail=f"Not saved: {check.message}")
        try:
            self._store.set(settings.api_key_env, key)
        except (CredentialError, OSError) as exc:
            raise HTTPException(status_code=500, detail="Could not write the key file") from exc
        return {"status": self._status(body.provider, settings), "check": _check_json(check)}

    async def test(self, provider: str) -> dict[str, Any]:
        """Test the key the agent would use now (environment first, then the key file)."""
        settings = self._lookup(provider)
        resolved = resolve_api_key(settings.api_key_env, self._store)
        if not resolved.value:
            raise HTTPException(status_code=400, detail="No key is set for this provider")
        check = await self.checker(provider, resolved.value, settings.base_url)
        return {"status": self._status(provider, settings), "check": _check_json(check)}

    def remove(self, provider: str) -> dict[str, Any]:
        """Delete the saved key; an environment variable, if set, stays in effect."""
        settings = self._lookup(provider)
        try:
            removed = self._store.delete(settings.api_key_env)
        except OSError as exc:
            raise HTTPException(status_code=500, detail="Could not write the key file") from exc
        return {"removed": removed, "status": self._status(provider, settings)}


def _check_json(check: KeyCheckResult | None) -> dict[str, Any] | None:
    return {"ok": check.ok, "message": check.message} if check is not None else None


def register_provider_key_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    service: ProviderKeyService,
) -> None:
    """Add the ``/settings/provider-keys`` routes to *app*."""

    @app.get("/settings/provider-keys")
    async def list_provider_keys(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return service.list()

    @app.post("/settings/provider-keys/save")
    async def save_provider_key(request: Request, body: SaveProviderKeyBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await service.save(body)

    @app.post("/settings/provider-keys/test")
    async def test_provider_key(request: Request, body: ProviderKeyBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await service.test(body.provider)

    @app.post("/settings/provider-keys/remove")
    async def remove_provider_key(request: Request, body: ProviderKeyBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return service.remove(body.provider)
