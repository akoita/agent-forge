"""An app that embeds the SDK keeps control of its own logging output."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from agent_forge import Agent
from agent_forge.config import ForgeConfig
from agent_forge.observability.logger import reset_logging

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _clean_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("AGENT_FORGE_LOGGING_LEVEL", raising=False)
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    reset_logging()
    root.handlers[:] = saved_handlers
    yield
    reset_logging()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def _library() -> logging.Logger:
    return logging.getLogger("agent_forge")


def test_an_app_without_logging_sees_warnings_only() -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.INFO)
    Agent(provider="anthropic", model="claude-haiku-5-5")
    assert root.handlers == []
    assert root.level == logging.INFO
    assert _library().level == logging.WARNING
    assert len(_library().handlers) == 1
    assert _library().propagate is False


def test_an_app_that_logs_keeps_its_handlers() -> None:
    root = logging.getLogger()
    host = logging.StreamHandler()
    root.handlers[:] = [host]
    root.setLevel(logging.DEBUG)
    Agent(provider="anthropic", model="claude-haiku-5-5")
    assert root.handlers == [host]
    assert root.level == logging.DEBUG
    assert _library().handlers == []
    assert _library().propagate is True
    assert not _library().isEnabledFor(logging.INFO)


def test_a_level_the_host_set_is_kept() -> None:
    _library().setLevel(logging.DEBUG)
    Agent(provider="anthropic", model="claude-haiku-5-5")
    assert _library().level == logging.DEBUG


def test_the_environment_variable_raises_the_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_FORGE_LOGGING_LEVEL", "INFO")
    Agent(provider="anthropic", model="claude-haiku-5-5")
    assert _library().level == logging.INFO


def test_a_config_with_a_level_sets_it() -> None:
    config = ForgeConfig()
    config.logging.level = "DEBUG"
    Agent(provider="anthropic", model="claude-haiku-5-5", config=config)
    assert _library().level == logging.DEBUG


def test_a_default_config_stays_quiet() -> None:
    Agent(provider="anthropic", model="claude-haiku-5-5", config=ForgeConfig())
    assert _library().level == logging.WARNING
