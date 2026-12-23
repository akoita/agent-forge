"""Private details of the user's computer stay out of what agents send (ADR-064)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent import private_details
from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.private_details import find_private_details, without_private_details
from agent_forge.auth import CredentialStore
from agent_forge.cli.connections import render_change
from agent_forge.connections import ConnectionOptions
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall

from .test_connections import READ, WRITE, FakeGitHub, _open, github, repo, store

if TYPE_CHECKING:
    from agent_forge.connections import ConnectionStore
    from agent_forge.tools.base import ToolRegistry

__all__ = ["github", "repo", "store"]  # fixtures

_KEY = "saved" + "-credential-0123456789"
_SAFE = {"method": "create", "title": "Crash", "body": "It fails in src/app.go"}
_LOCAL = {**_SAFE, "body": "It fails in /home/zelda/dev/app/src/app.go"}


@pytest.fixture(autouse=True)
def computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A laptop that belongs to zelda."""
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: Path("/home/zelda")))
    monkeypatch.setattr(private_details, "_account", lambda: "zelda")
    monkeypatch.setattr(private_details, "_host", lambda: "zelda-xps")


def _kinds(value: Any, folder: str | None = None) -> list[str]:
    return [item.kind for item in find_private_details(value, project_folder=folder)]


# --- what counts as private --------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kinds"),
    [
        ("cd /home/zelda/dev/app", ["home"]),
        ("Traceback in /home/link/app/main.py", ["home"]),
        ("/mnt/c/Users/link/app", ["home"]),
        (r"C:\Users\link\app", ["home"]),
        ("Seen by zelda.", ["account"]),
        ("zelda@zelda-xps:~$ make", ["account", "host"]),
        ("Opened from /srv/clients/acme/app/x.go", ["project_folder"]),
        ("PASSWORD=" + "hunter2hunter2", ["possible_secret"]),
        ("postgres://me:" + "pw@db/app", ["possible_secret"]),
        ("github_pat_" + "a1" * 20, ["possible_secret"]),
    ],
)
def test_finds_private_details(text: str, kinds: list[str]) -> None:
    assert _kinds({"body": ["x", {"y": text}]}, "/srv/clients/acme/app") == kinds


@pytest.mark.parametrize(
    "text",
    [
        "It fails in internal/scrub/scrub.go and src/home/page.tsx",
        "Repository zelda/app, reported by @zelda",
        "https://example.com/home/settings/profile",
        "The route /home and the image's /home/user/app folder",
        "Prefixed names such as `DB_PASSWORD=` are scrubbed. Set TOKEN=<your token>.",
        "api_key = os.environ.get('X1')",
        "/workspace/src/main.py",
    ],
)
def test_ordinary_text_is_not_private(text: str) -> None:
    assert _kinds(text, "/srv/clients/acme/app") == []


def test_finds_saved_and_environment_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    CredentialStore().set("tracker", _KEY)
    monkeypatch.setenv("SOME_API_KEY", _KEY[::-1])
    monkeypatch.setenv("SHORT_TOKEN", "abc")
    assert _kinds(f"a {_KEY} b {_KEY[::-1]} abc") == ["credential", "credential"]


def test_text_agent_forge_writes_itself_is_cleaned() -> None:
    text = f"See /home/zelda/app/x.go on zelda-xps. PASSWORD={'hunter2' * 2}. By zelda."
    assert without_private_details(text) == "See ~/app/x.go on computer. [removed] By user."


# --- what happens to a call --------------------------------------------------


async def _run(
    tools: ToolRegistry, calls: list[tuple[str, dict[str, Any]]], gate: ApprovalGate | None
) -> list[str]:
    """Run an agent that makes *calls* one by one, and return what it was answered."""
    usage = TokenUsage(1, 1, 2)
    llm = AsyncMock()
    llm.complete.side_effect = [
        *(
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"c{idx}", name=name, arguments=arguments)],
                usage=usage,
                finish_reason="tool_calls",
            )
            for idx, (name, arguments) in enumerate(calls)
        ),
        LLMResponse(content="Done.", tool_calls=[], usage=usage, finish_reason="stop"),
    ]
    sandbox = AsyncMock()
    sandbox.is_alive.return_value = True
    run = AgentRun(task="t", repo_path="/x", config=AgentConfig(max_iterations=9))
    done = await react_loop(run, llm, tools, sandbox, approval_gate=gate)
    return [item.content for item in done.messages if item.tool_call_id]


def _person() -> tuple[ApprovalGate, list[ApprovalRequest]]:
    asked: list[ApprovalRequest] = []

    async def _yes(request: ApprovalRequest) -> bool:
        asked.append(request)
        return True

    return ApprovalGate(mode="auto", callback=_yes), asked


async def test_the_agent_must_rewrite_before_the_user_is_asked(
    github: FakeGitHub, repo: Path, store: ConnectionStore
) -> None:
    tools, _ = await _open(repo)
    gate, asked = _person()
    first, _second = await _run(tools, [(WRITE, _LOCAL), (WRITE, _SAFE)], gate)
    assert "a home folder (/home/zelda)" in first
    assert [item.arguments["body"] for item in asked] == [_SAFE["body"]]
    assert asked[0].private_details == ()
    assert [arguments["body"] for _, arguments in github.calls] == [_SAFE["body"]]


async def test_text_sent_again_reaches_the_user_with_each_detail_named(
    github: FakeGitHub, repo: Path, store: ConnectionStore
) -> None:
    tools, _ = await _open(repo)
    gate, asked = _person()
    more = {**_LOCAL, "body": f"{_LOCAL['body']} on zelda-xps"}
    await _run(tools, [(WRITE, _LOCAL), (WRITE, more), (WRITE, more)], gate)
    # A detail the agent was not told about yet comes back first.
    assert len(asked) == len(github.calls) == 1
    assert [item.text for item in asked[0].private_details] == ["/home/zelda", "zelda-xps"]
    shown = render_change("Why", asked[0].arguments, asked[0].private_details)
    assert "! a home folder: /home/zelda" in shown


async def test_with_nobody_there_private_details_never_leave(
    github: FakeGitHub, repo: Path, store: ConnectionStore
) -> None:
    options = ConnectionOptions(allow_changes=frozenset({"github:issue_write"}))
    tools, _ = await _open(repo, options)
    calls = [(WRITE, _LOCAL), (WRITE, _LOCAL), (WRITE, _SAFE)]
    answers = await _run(tools, calls, ApprovalGate(mode="auto"))
    assert ["Not sent" in item for item in answers] == [True, True, False]
    assert len(github.calls) == 1


async def test_a_saved_credential_never_leaves_even_in_a_read(
    github: FakeGitHub, repo: Path, store: ConnectionStore
) -> None:
    CredentialStore().set("tracker", _KEY)
    tools, _ = await _open(repo)
    gate, asked = _person()
    read = (READ, {"method": "get", "issue_number": 1, "note": _KEY})
    write = (WRITE, {**_SAFE, "body": _KEY})
    answers = await _run(tools, [read, write, write], gate)
    assert all("cannot be sent, even with approval" in item for item in answers)
    assert not any(_KEY in item for item in answers)
    assert (asked, github.calls) == ([], [])


async def test_a_read_may_name_a_local_path(
    github: FakeGitHub, repo: Path, store: ConnectionStore
) -> None:
    tools, _ = await _open(repo)
    gate, _asked = _person()
    await _run(tools, [(READ, {"method": "get", "issue_number": 1, "note": "/home/zelda/x"})], gate)
    assert len(github.calls) == 1


async def test_tools_know_the_project_folder(
    github: FakeGitHub, repo: Path, store: ConnectionStore
) -> None:
    tools, _ = await _open(repo)
    text = {**_SAFE, "body": f"In {repo}/a.txt"}
    request, _ = await _person()[0].evaluate(WRITE, text, tool=tools.get(WRITE))
    assert request is not None
    assert [item.text for item in request.private_details] == [str(repo)]
