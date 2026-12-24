"""What Studio's model picker shows about a model: its company, provider and price.

A model's *company* made it; its *provider* is the API that serves it. They
differ behind a gateway: Claude through OpenRouter is an Anthropic model served
by the ``openrouter`` provider.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Display names by provider name or gateway vendor prefix. Unlisted ones show as written.
COMPANY_NAMES: dict[str, str] = {
    "anthropic": "Anthropic",
    "deepseek": "DeepSeek",
    "gemini": "Google",
    "google": "Google",
    "meta-llama": "Meta",
    "mistral": "Mistral AI",
    "mistralai": "Mistral AI",
    "moonshot": "Moonshot AI",
    "moonshotai": "Moonshot AI",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "qwen": "Qwen",
    "x-ai": "xAI",
}


def model_company(model: str, provider: str) -> str:
    """Return the display name of the company behind *model*.

    Args:
        model: Model id, for example ``"anthropic/claude-haiku-5-5"``.
        provider: Provider that serves it. Names the company when the id has no
            ``vendor/`` prefix.

    Returns:
        The company's name, or ``""`` when neither argument names one.
    """
    vendor, slash, _ = model.strip().partition("/")
    key = vendor if slash and vendor else provider
    return COMPANY_NAMES.get(key.lower(), key)


def model_option_meta(
    model: str, provider: str, pricing_overrides: Mapping[str, Mapping[str, float]]
) -> dict[str, Any]:
    """Return the ``_meta`` of one model choice; ACP clients may ignore it.

    Prices are USD per million tokens and are left out when unknown.
    """
    from agent_forge.observability.cost import lookup_model_pricing

    details: dict[str, Any] = {"company": model_company(model, provider), "provider": provider}
    rates = lookup_model_pricing(model, pricing_overrides=pricing_overrides)
    if rates and "input_cost_per_token" in rates and "output_cost_per_token" in rates:
        details["inputPerMillion"] = round(float(rates["input_cost_per_token"]) * 1_000_000, 4)
        details["outputPerMillion"] = round(float(rates["output_cost_per_token"]) * 1_000_000, 4)
    return {"agentForge": details}
