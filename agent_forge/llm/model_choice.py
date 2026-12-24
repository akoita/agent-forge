"""Choose among the models a user configured, by provider and price."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.config import provider_models

if TYPE_CHECKING:
    from agent_forge.config import ForgeConfig


def _blended_price(model: str, config: ForgeConfig) -> float | None:
    """Return input plus output USD per token for *model*, or ``None`` if unknown."""
    from agent_forge.observability.cost import build_pricing_overrides, lookup_model_pricing

    rates = lookup_model_pricing(model, pricing_overrides=build_pricing_overrides(config))
    if not rates:
        return None
    return float(rates.get("input_cost_per_token", 0.0)) + float(
        rates.get("output_cost_per_token", 0.0)
    )


def _model_providers(config: ForgeConfig) -> dict[str, set[str]]:
    """Map each configured model id to the providers it is configured for."""
    providers: dict[str, set[str]] = {}
    for name, settings in config.providers.items():
        if settings.default_model:
            providers.setdefault(settings.default_model, set()).add(name)
    for profile in config.model_profiles.values():
        providers.setdefault(profile.model, set()).add(profile.provider)
    return providers


def model_providers(cfg: ForgeConfig) -> dict[str, list[str]]:
    """Map each configured model id to the providers that serve it.

    A picker lists every provider's default model and every model profile.
    Picking one must also switch the provider, or the request goes to the wrong
    API (for example an OpenRouter model id sent to Gemini).

    Args:
        cfg: Loaded configuration.

    Returns:
        Model id to provider names, in configuration order.
    """
    mapping: dict[str, list[str]] = {}

    def _add(model: str, provider: str) -> None:
        cleaned = model.strip()
        if not cleaned or not provider:
            return
        providers = mapping.setdefault(cleaned, [])
        if provider not in providers:
            providers.append(provider)

    _add(cfg.agent.default_model, cfg.agent.default_provider)
    for prov_name, prov in cfg.providers.items():
        for model in provider_models(prov_name, prov):
            _add(model, prov_name)
    for profile in cfg.model_profiles.values():
        _add(profile.model, profile.provider)
    return mapping


def cheaper_models(current_model: str, provider: str, config: ForgeConfig) -> list[str]:
    """Return *provider*'s configured models priced below *current_model*, cheapest first.

    Models without a known price are left out, so the list never suggests a
    switch it cannot justify. It is empty when the current price is unknown.
    """
    current = _blended_price(current_model, config)
    if current is None:
        return []
    priced: list[tuple[float, str]] = []
    for model, served_by in _model_providers(config).items():
        price = _blended_price(model, config) if provider in served_by else None
        if price is not None and price < current:
            priced.append((price, model))
    return [model for _, model in sorted(priced, key=lambda item: item[0])]
