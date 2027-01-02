"""Agent Forge — an open, model-agnostic coding agent runtime with verified results.

The names below are the stable public API (#287). They load lazily, so
``import agent_forge`` stays cheap. See ``docs/features/python-sdk.md``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

__version__ = "0.26.2"

#: Public name -> module that defines it. Covered by tests/unit/test_public_api.py.
_PUBLIC: dict[str, str] = {
    # High-level API
    "Agent": "agent_forge.sdk",
    "RunResult": "agent_forge.sdk",
    "DelegatedResult": "agent_forge.sdk",
    "run": "agent_forge.sdk",
    "load_config": "agent_forge.config",
    "ForgeConfig": "agent_forge.config",
    # Seam 1: the model loop
    "react_loop": "agent_forge.agent.core",
    "AgentRun": "agent_forge.agent.models",
    "AgentConfig": "agent_forge.agent.models",
    "RunState": "agent_forge.agent.models",
    "LLMProvider": "agent_forge.llm.base",
    "LLMConfig": "agent_forge.llm.base",
    "LLMResponse": "agent_forge.llm.base",
    "Message": "agent_forge.llm.base",
    "Role": "agent_forge.llm.base",
    "TokenUsage": "agent_forge.llm.base",
    "ToolCall": "agent_forge.llm.base",
    "ToolDefinition": "agent_forge.llm.base",
    # Seam 2: the execution sandbox
    "Sandbox": "agent_forge.sandbox.base",
    "SandboxConfig": "agent_forge.sandbox.base",
    "ExecResult": "agent_forge.sandbox.base",
    "create_sandbox": "agent_forge.sandbox.factory",
    # Seam 3: the durable session log
    "SessionStore": "agent_forge.sdk",
    "Session": "agent_forge.sdk_session",
    "FileSessionStore": "agent_forge.sdk",
    "RunJournal": "agent_forge.agent.journal",
    "replay_journal": "agent_forge.agent.journal",
    # Tools, policy and events
    "Tool": "agent_forge.tools.base",
    "ToolResult": "agent_forge.tools.base",
    "ToolRegistry": "agent_forge.tools.base",
    "create_default_registry": "agent_forge.tools",
    "ApprovalGate": "agent_forge.agent.approvals",
    "ApprovalRequest": "agent_forge.agent.approvals",
    "ApprovalAnswer": "agent_forge.agent.waiting_approvals",
    "WaitingApproval": "agent_forge.agent.waiting_approvals",
    "WaitingApprovalError": "agent_forge.agent.waiting_approvals",
    "FunctionTool": "agent_forge.tools.function_tool",
    "function_tool": "agent_forge.tools.function_tool",
    "Hook": "agent_forge.agent.hooks",
    "HookRunner": "agent_forge.agent.hooks",
    "EventBus": "agent_forge.orchestration.events",
    "EventType": "agent_forge.orchestration.events",
}

__all__ = [
    "Agent",
    "AgentConfig",
    "AgentRun",
    "ApprovalAnswer",
    "ApprovalGate",
    "ApprovalRequest",
    "DelegatedResult",
    "EventBus",
    "EventType",
    "ExecResult",
    "FileSessionStore",
    "ForgeConfig",
    "FunctionTool",
    "Hook",
    "HookRunner",
    "LLMConfig",
    "LLMProvider",
    "LLMResponse",
    "Message",
    "Role",
    "RunJournal",
    "RunResult",
    "RunState",
    "Sandbox",
    "SandboxConfig",
    "Session",
    "SessionStore",
    "TokenUsage",
    "Tool",
    "ToolCall",
    "ToolDefinition",
    "ToolRegistry",
    "ToolResult",
    "WaitingApproval",
    "WaitingApprovalError",
    "__version__",
    "create_default_registry",
    "create_sandbox",
    "function_tool",
    "load_config",
    "react_loop",
    "replay_journal",
    "run",
]

if TYPE_CHECKING:
    from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
    from agent_forge.agent.core import react_loop
    from agent_forge.agent.hooks import Hook, HookRunner
    from agent_forge.agent.journal import RunJournal, replay_journal
    from agent_forge.agent.models import AgentConfig, AgentRun, RunState
    from agent_forge.agent.waiting_approvals import (
        ApprovalAnswer,
        WaitingApproval,
        WaitingApprovalError,
    )
    from agent_forge.config import ForgeConfig, load_config
    from agent_forge.llm.base import (
        LLMConfig,
        LLMProvider,
        LLMResponse,
        Message,
        Role,
        TokenUsage,
        ToolCall,
        ToolDefinition,
    )
    from agent_forge.orchestration.events import EventBus, EventType
    from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
    from agent_forge.sandbox.factory import create_sandbox
    from agent_forge.sdk import (
        Agent,
        DelegatedResult,
        FileSessionStore,
        RunResult,
        SessionStore,
        run,
    )
    from agent_forge.sdk_session import Session
    from agent_forge.tools import create_default_registry
    from agent_forge.tools.base import Tool, ToolRegistry, ToolResult
    from agent_forge.tools.function_tool import FunctionTool, function_tool


def __getattr__(name: str) -> Any:
    module = _PUBLIC.get(name)
    if module is None:
        msg = f"module 'agent_forge' has no attribute '{name}'"
        raise AttributeError(msg)
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
