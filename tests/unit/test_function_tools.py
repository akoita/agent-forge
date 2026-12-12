"""Tests for function tools (#570)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal

import pytest
from pydantic import BaseModel

from agent_forge import Agent, ApprovalRequest, FunctionTool, function_tool
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply
from agent_forge.tools.function_tool import parse_docstring

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


class Address(BaseModel):
    city: str
    zip_code: str | None = None


@function_tool(read_only=True)
def lookup_price(sku: str, currency: Literal["usd", "eur"] = "usd", qty: int = 1) -> dict:
    """Look up a product's price.

    Args:
        sku: The product's stock-keeping unit.
        currency: Currency of the
            returned price.
        qty: How many units.

    Returns:
        The price record.
    """
    return {"sku": sku, "total": 2.5 * qty, "currency": currency}


def test_schema_comes_from_hints_and_docstring() -> None:
    assert isinstance(lookup_price, FunctionTool)
    assert lookup_price.name == "lookup_price"
    assert lookup_price.description == "Look up a product's price."
    params = lookup_price.parameters
    assert params["required"] == ["sku"]
    assert params["additionalProperties"] is False
    props = params["properties"]
    assert props["sku"] == {"type": "string", "description": "The product's stock-keeping unit."}
    assert props["currency"]["enum"] == ["usd", "eur"]
    assert props["currency"]["description"] == "Currency of the returned price."
    assert props["qty"]["default"] == 1
    assert "title" not in json.dumps(params)
    assert lookup_price.side_effecting is False
    assert lookup_price.requires_approval is False


def test_nested_models_are_inlined() -> None:
    def ship(to: Address, items: list[str]) -> str:
        """Ship items."""
        return f"{len(items)} to {to.city}"

    tool = FunctionTool(ship)
    params = tool.parameters
    assert "$defs" not in json.dumps(params)
    assert params["properties"]["to"]["properties"]["city"] == {"type": "string"}
    assert tool.side_effecting is True
    assert tool.requires_approval is True
    assert tool.approval_category == "function_tool"
    assert "ship" in tool.approval_summary({"items": ["a"]})


async def test_execute_validates_and_renders() -> None:
    result = await lookup_price.execute({"sku": "A1", "qty": 2}, sandbox=None)  # type: ignore[arg-type]
    assert result.error is None
    assert json.loads(result.output) == {"sku": "A1", "total": 5.0, "currency": "usd"}

    bad = await lookup_price.execute({"sku": "A1", "currency": "gbp"}, sandbox=None)  # type: ignore[arg-type]
    assert bad.exit_code == 2
    assert "currency" in (bad.error or "")
    extra = await lookup_price.execute({"sku": "A1", "nope": 1}, sandbox=None)  # type: ignore[arg-type]
    assert "nope" in (extra.error or "")


async def test_models_and_async_functions() -> None:
    @function_tool(name="where")
    async def where_is(to: Address) -> Address:
        await asyncio.sleep(0)
        return to

    result = await where_is.execute({"to": {"city": "Paris"}}, sandbox=None)  # type: ignore[arg-type]
    assert json.loads(result.output) == {"city": "Paris", "zip_code": None}


async def test_errors_and_timeouts_reach_the_model() -> None:
    def boom(x: int) -> str:
        raise RuntimeError(f"bad {x}")

    failed = await FunctionTool(boom).execute({"x": 3}, sandbox=None)  # type: ignore[arg-type]
    assert failed.exit_code == 1
    assert failed.error == "boom failed: RuntimeError: bad 3"

    async def slow() -> str:
        await asyncio.sleep(5)
        return "late"

    timed = await FunctionTool(slow, timeout_seconds=0.05).execute({}, sandbox=None)  # type: ignore[arg-type]
    assert timed.exit_code == 124


def test_bad_definitions_are_refused() -> None:
    def untyped(x):  # type: ignore[no-untyped-def]
        return x

    with pytest.raises(TypeError, match="needs a type hint"):
        FunctionTool(untyped)

    def star(*args: int) -> None:
        return None

    with pytest.raises(TypeError, match=r"\*args"):
        FunctionTool(star)
    with pytest.raises(ValueError, match="Invalid tool name"):
        FunctionTool(lookup_price.fn, name="bad name")


def test_docstring_parser() -> None:
    summary, args = parse_docstring(
        """Do it.

        More text.

        Args:
            a (int): First.
            b: Second
                continues.
        """
    )
    assert summary == "Do it.\n\nMore text."
    assert args == {"a": "First.", "b": "Second continues."}


def _agent(model: ScriptedModel, **kwargs: object) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=5,
        **kwargs,  # type: ignore[arg-type]
    )


def test_agent_calls_a_function_tool(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"README.md": "shop\n"})
    seen: list[str] = []

    def total(messages: list) -> object:  # type: ignore[type-arg]
        seen.append(messages[-1].content)
        return reply("It costs 7.5 usd.")

    model = ScriptedModel([call("lookup_price", sku="B2", qty=3), total])
    result = _agent(model, tools=[lookup_price]).run_sync("Price of 3 B2?", repo=repo)

    assert result.state == "completed", result.error
    assert result.message == "It costs 7.5 usd."
    assert json.loads(seen[0])["total"] == 7.5
    assert "lookup_price" in model.tools_offered[0]


def test_plain_functions_become_tools_and_go_through_approval(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"README.md": "x\n"})
    sent: list[str] = []
    asked: list[ApprovalRequest] = []

    def send_email(to: str, body: str) -> str:
        """Send an email."""
        sent.append(to)
        return "sent"

    async def approve(request: ApprovalRequest) -> bool:
        asked.append(request)
        return request.arguments["to"].endswith("@example.com")

    model = ScriptedModel(
        [
            call("send_email", to="a@example.com", body="hi"),
            call("send_email", to="x@evil.test", body="hi"),
            reply("done"),
        ]
    )
    result = _agent(model, tools=[send_email], on_approval=approve).run_sync("Mail", repo=repo)

    assert result.state == "completed", result.error
    assert sent == ["a@example.com"]
    assert [r.category for r in asked] == ["function_tool", "function_tool"]
    denied = [m for m in result.run.messages if m.role.value == "tool"][1]
    assert "denied" in (denied.content or "").lower()


def test_tool_name_clashes_are_refused(tmp_path: Path) -> None:
    def read_file(path: str) -> str:
        return path

    def other(x: int) -> int:
        return x

    with pytest.raises(ValueError, match="share a name"):
        Agent(api_key="unused", tools=[other, FunctionTool(other)])
    model = ScriptedModel([reply("hi")])
    agent = _agent(model, tools=[read_file])
    with pytest.raises(ValueError, match="already used by a built-in"):
        agent.run_sync("x", repo=init_repo(tmp_path / "r", {"a": "b"}))
