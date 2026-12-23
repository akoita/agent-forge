"""Picking a model in an ACP session also picks the provider that serves it."""

from __future__ import annotations

import json

from agent_forge.acp.protocol import build_session_config_options, model_providers
from agent_forge.acp.server import ACPServer, ACPSession
from agent_forge.config import ForgeConfig
from agent_forge.model_preference import preferences_path, remembered_model


def _model_option(config: ForgeConfig, provider: str, model: str) -> dict:
    options = build_session_config_options(
        mode_id="code",
        provider=provider,
        model=model,
        execution_mode="tool_calling",
        config=config,
    )
    return next(o for o in options if o["id"] == "model")


def test_model_providers_maps_defaults_to_their_provider() -> None:
    mapping = model_providers(ForgeConfig())
    assert mapping["claude-sonnet-5-6"] == ["anthropic"]
    assert mapping["anthropic/claude-sonnet-5.6"] == ["openrouter"]
    assert mapping["gemini-helium"][0] == "gemini"


def test_selecting_another_providers_model_switches_provider() -> None:
    server = ACPServer(config=ForgeConfig())
    session = ACPSession(session_id="s1", cwd="/tmp", provider="gemini")

    assert server._apply_config_change(session, "model", "claude-sonnet-5-6") is None

    assert session.model == "claude-sonnet-5-6"
    assert session.provider == "anthropic"


def test_selecting_unknown_model_keeps_provider() -> None:
    server = ACPServer(config=ForgeConfig())
    session = ACPSession(session_id="s1", cwd="/tmp", provider="gemini")

    assert server._apply_config_change(session, "model", "gemini-4-neon-preview") is None

    assert session.provider == "gemini"


def test_model_options_name_the_provider() -> None:
    option = _model_option(ForgeConfig(), "anthropic", "claude-sonnet-5-6")
    names = {o["value"]: o["name"] for o in option["options"]}

    assert names["claude-sonnet-5-6"] == "claude-sonnet-5-6 · anthropic"
    assert names["anthropic/claude-sonnet-5.6"] == "anthropic/claude-sonnet-5.6 · openrouter"
    assert option["options"][0]["value"] == "claude-sonnet-5-6"


def _details(option: dict) -> dict[str, dict]:
    return {o["value"]: o["_meta"]["agentForge"] for o in option["options"]}


def test_model_options_name_the_company_apart_from_the_provider() -> None:
    config = ForgeConfig()
    gemini = config.providers["gemini"].default_model
    details = _details(_model_option(config, "gemini", gemini))

    assert details[gemini]["company"] == "Google"
    assert details["claude-haiku-5-5"]["company"] == "Anthropic"
    routed = details[config.providers["openrouter"].default_model]
    assert (routed["company"], routed["provider"]) == ("Anthropic", "openrouter")


def test_model_options_carry_prices_only_when_known() -> None:
    config = ForgeConfig()
    config.providers["openai-compatible"].models = ["my-local-model"]
    details = _details(_model_option(config, "anthropic", "claude-haiku-5-5"))

    assert details["claude-haiku-5-5"]["inputPerMillion"] == 0.1
    assert details["claude-haiku-5-5"]["outputPerMillion"] == 0.5
    assert details["my-local-model"] == {
        "company": "openai-compatible",
        "provider": "openai-compatible",
    }


def test_picker_lists_every_supported_model_without_profiles() -> None:
    config = ForgeConfig()
    config.model_profiles = {}
    option = _model_option(config, "gemini", "gemini-helium")
    values = [o["value"] for o in option["options"]]

    for model in (
        "gemini-4-carbon",
        "gemini-4-neon",
        "gpt-6.2-astra",
        "gpt-6-luna",
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
        "claude-opus-5-6",
        "claude-fable-5-2",
        "deepseek-flash",
        "deepseek-v4-pro",
        "kimi-k3.1-pro",
        "mistral-5-nano",
    ):
        assert model in values
    assert model_providers(config)["claude-haiku-5-5"] == ["anthropic"]


def test_provider_models_setting_replaces_builtin_list() -> None:
    config = ForgeConfig()
    config.model_profiles = {}
    config.providers["anthropic"].models = ["claude-haiku-5-5"]
    values = [o["value"] for o in _model_option(config, "gemini", "gemini-helium")["options"]]

    assert "claude-haiku-5-5" in values
    assert "claude-opus-5-6" not in values


def test_new_sessions_start_with_the_last_picked_model() -> None:
    server = ACPServer(config=ForgeConfig())
    session = ACPSession(session_id="s1", cwd="/tmp", provider="gemini")
    assert server._apply_config_change(session, "model", "claude-haiku-5-5") is None
    server._remember_model(session)

    restarted = ACPServer(config=ForgeConfig())
    assert restarted._default_session_provider() == "anthropic"
    assert restarted._default_session_model() == "claude-haiku-5-5"


def test_a_remembered_model_that_was_replaced_moves_to_its_successor() -> None:
    preferences_path().parent.mkdir(parents=True, exist_ok=True)
    for provider, old, new in (
        ("gemini", "gemini-4-hydrogen", "gemini-helium"),
        ("anthropic", "claude-opus-5-5", "claude-opus-5-6"),
        ("anthropic", "claude-haiku-5-5", "claude-haiku-5-5"),
    ):
        preferences_path().write_text(json.dumps({"provider": provider, "model": old}))
        assert remembered_model({provider}) == (provider, new)


def test_cli_override_beats_the_remembered_model() -> None:
    server = ACPServer(config=ForgeConfig())
    session = ACPSession(
        session_id="s1", cwd="/tmp", provider="anthropic", model="claude-haiku-5-5"
    )
    server._remember_model(session)

    pinned = ACPServer(config=ForgeConfig(), model_override="gemini-4-neon")
    assert pinned._default_session_model() == "gemini-4-neon"
    assert pinned._default_session_provider() == ForgeConfig().agent.default_provider
