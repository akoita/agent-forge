"""``/super`` and ``/threads`` in terminal chat, on the threads Studio uses (RFC-013)."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.access import AccessAnswer
from agent_forge.agent.approvals import LANDING_CATEGORY, ApprovalRequest
from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.super_agent.super_dispatch import DispatchRequest, run_admitted_tickets
from agent_forge.super_agent.turn_roles import (
    AGENT_SHARED_CHAT_NOTE,
    SUPERVISOR_PROMPT_OPENING,
    has_supervisor_prompt,
    keep_supervisor_categories,
    supervisor_categories,
    turn_roles,
)
from agent_forge.testing import FolderSandbox
from agent_forge.tools import create_default_registry
from agent_forge.tools.sandbox_permission import HOST_ACCESS_CATEGORY

from .test_super_threads import _FakeWorkers, _git, _init_repo

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    return _init_repo(tmp_path / "repo")


def _use(call_id: str, name: str, **arguments: Any) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
        usage=TokenUsage(1, 1, 2),
        finish_reason="tool_calls",
    )


def _say(text: str) -> LLMResponse:
    return LLMResponse(content=text, usage=TokenUsage(1, 1, 2), finish_reason="stop")


_START = _use("s1", "start_thread", title="Raise VALUE", instructions="Set VALUE to 2 in app.py.")


class _Chat:
    """A real chat whose model is scripted and whose workers are fakes."""

    def __init__(self, repo: Path, replies: list[LLMResponse], workers: Any, **options: Any):
        self.repo = repo
        self.seen: list[list[Message]] = []
        self.printed: list[str] = []
        self.asked: list[ApprovalRequest] = []
        self.answers: list[bool] = []
        script = list(replies)
        llm = self.llm = AsyncMock()

        async def _complete(messages: list[Message], **_kwargs: Any) -> LLMResponse:
            self.seen.append(list(messages))
            return script.pop(0)

        async def _ask(request: ApprovalRequest) -> AccessAnswer:
            self.asked.append(request)
            return AccessAnswer(self.answers.pop(0))

        llm.complete.side_effect = _complete
        cfg = ForgeConfig()
        self.session = DevSession(
            repo_path=str(repo), provider=cfg.agent.default_provider, model=cfg.agent.default_model
        )
        options.setdefault("ask_access", _ask)
        self.runtime = ChatSessionRuntime(
            cfg,
            self.session,
            SessionStore(base_dir=repo.parent / "sessions"),
            sandbox_factory=FolderSandbox.factory,
            provider_factory=lambda _c, _p, _k: llm,
            tools_factory=lambda: create_default_registry(load_plugins=False),
            api_key_resolver=lambda _c, _p: "k",
            thread_dispatch=workers,
            **options,
        )

    @property
    def text(self) -> str:
        return "\n".join(self.printed)

    @property
    def thread(self) -> str:
        found = re.search(r"tkt-[0-9a-f]+", self.text)
        assert found, self.text
        return found.group()

    async def until(self, text: str) -> None:
        async with asyncio.timeout(60):
            while text not in self.text:
                await asyncio.sleep(0.02)

    async def type(self, *lines: str | Callable[[], Any]) -> None:
        """Type *lines*. A function may wait first, and returns the line to type."""
        typed = iter([*lines, "/exit"])

        async def _next(_prompt: str) -> str:
            line = next(typed)
            return line if isinstance(line, str) else str(await line())

        await run_chat_repl(
            self.runtime,
            input_fn=_next,
            output_fn=self.printed.append,
            status_fn=self.printed.append,
            stream_tokens=False,
        )


async def test_a_thread_is_started_announced_and_applied(repo: Path) -> None:
    chat = _Chat(
        repo,
        [_START, _say("Started one thread."), _say("VALUE is 2.")],
        _FakeWorkers(change={"app.py": "VALUE = 2\n"}),
    )

    async def _once_ready() -> str:
        await chat.until("[ready, not checked] Raise VALUE")
        return f"/threads {chat.thread.removeprefix('tkt-')[:6]}"

    async def _diff() -> str:
        return f"/threads {chat.thread} diff"

    async def _apply() -> str:
        assert (repo / "app.py").read_text() == "VALUE = 1\n"
        return f"/threads {chat.thread} apply"

    await chat.type("/super Raise VALUE to 2", _once_ready, _diff, _apply, "What is VALUE?")

    assert "Files: app.py" in chat.text
    assert "+VALUE = 2" in chat.text
    assert (repo / "app.py").read_text() == "VALUE = 2\n"
    assert _git(repo, "log", "--oneline").count("\n") == 1  # applied, not committed
    # The Super-Agent answered in its own role; then the Agent got its own prompt back.
    assert chat.seen[0][0].content.startswith(SUPERVISOR_PROMPT_OPENING)
    assert [turn.prompt for turn in chat.session.turns] == ["Raise VALUE to 2", "What is VALUE?"]
    assert turn_roles(chat.session, "agent") == ["supervisor", "agent"]
    agent = chat.seen[-1]
    assert sum(m.role is Role.SYSTEM for m in agent) == 1
    assert not agent[0].content.startswith(SUPERVISOR_PROMPT_OPENING)
    assert AGENT_SHARED_CHAT_NOTE in agent[0].content
    assert any(m.content == "Raise VALUE to 2" for m in agent)


@pytest.mark.parametrize("person", [True, False])
async def test_landing_needs_a_yes_once_the_agent_took_a_turn(repo: Path, person: bool) -> None:
    options: dict[str, Any] = {} if person else {"ask_access": None}
    chat = _Chat(repo, [], _FakeWorkers(change={"app.py": "VALUE = 2\n"}), **options)
    script = [_say("Hello."), _START, _say("Started."), None, _say("Not applied.")]

    async def _complete(messages: list[Message], **_kwargs: Any) -> LLMResponse:
        chat.seen.append(list(messages))
        reply = script.pop(0)
        return reply or _use("a1", "apply_thread", thread_id=chat.thread)

    chat.llm.complete.side_effect = _complete
    chat.answers = [False]

    async def _land() -> str:
        await chat.until("[ready, not checked]")
        return "/super Apply it"

    await chat.type("/access full", "Hi", "/super Raise VALUE", _land)

    # Full access does not cover it, and with nobody to ask it is refused.
    assert [request.category for request in chat.asked] == [LANDING_CATEGORY] * person
    assert "Not applied." in chat.text
    assert (repo / "app.py").read_text() == "VALUE = 1\n"


async def test_rewind_goes_back_over_a_super_agent_turn(repo: Path) -> None:
    replies = [_say("Hello."), _START, _say("Started."), _say("Hello again.")]
    chat = _Chat(repo, replies, _FakeWorkers())
    await chat.type("Hi", "/super Raise VALUE", "/rewind", "/rewind 1", "Hi again")
    # As in Studio, a Super-Agent turn has no checkpoint of its own.
    assert "2. Raise VALUE (no checkpoint)" in chat.text
    assert [turn.prompt for turn in chat.session.turns] == ["Hi again"]
    assert turn_roles(chat.session, "agent") == ["agent"]
    assert not chat.seen[-1][0].content.startswith(SUPERVISOR_PROMPT_OPENING)


async def test_leaving_waits_for_a_thread_or_stops_it(repo: Path) -> None:
    counts: list[int] = []

    def _answer(wait: bool, workers: _FakeWorkers) -> Callable[[int], Any]:
        async def _ask(count: int) -> bool:
            counts.append(count)
            workers.gate.set() if wait else None
            return wait

        return _ask

    held = _FakeWorkers(hold=True)
    waited = _Chat(repo, [_START, _say("Started.")], held, ask_to_wait=_answer(True, held))
    await waited.type("/super Raise VALUE")
    assert "Waiting for 1 thread." in waited.text
    assert f"[thread {waited.thread}] [ready, not checked]" in waited.text

    held = _FakeWorkers(hold=True)
    stopped = _Chat(repo, [_START, _say("Started.")], held, ask_to_wait=_answer(False, held))
    await stopped.type("/super Raise VALUE")
    assert counts == [1, 1]
    assert "Waiting" not in stopped.text
    states = {t["status"] for t in stopped.runtime._chat_threads().service.list_threads(repo)}
    assert states == {"ready", "cancelled"}


class _AskingWorkers(_FakeWorkers):
    """A worker that asks to reach a host before it finishes."""

    allowed: bool | None = None

    async def __call__(self, request: DispatchRequest) -> Any:
        assert request.host_approver is not None
        self.allowed = await request.host_approver(
            ApprovalRequest(
                "request_sandbox_permission",
                {"hosts": ["pkgs.example.com"], "reason": "to install"},
                HOST_ACCESS_CATEGORY,
                "",
            )
        )
        return await super().__call__(request)


async def test_a_host_request_is_answered_from_the_prompt(repo: Path) -> None:
    workers = _AskingWorkers()
    chat = _Chat(repo, [_START, _say("Started.")], workers)

    async def _allow() -> str:
        await chat.until("Asks to reach pkgs.example.com: to install")
        return f"/threads {chat.thread} allow"

    await chat.type("/super Raise VALUE", _allow)
    assert workers.allowed is True
    assert "] Allowed for this run: pkgs.example.com" in chat.text
    assert chat.text.count("[needs you]") == 1  # the request, not the answer


@pytest.mark.parametrize("person", [True, False])
async def test_a_host_request_while_leaving(repo: Path, person: bool) -> None:
    workers = _AskingWorkers()
    options: dict[str, Any] = {} if person else {"ask_access": None}
    chat = _Chat(repo, [_START, _say("Started.")], workers, **options)
    chat.answers = [True]
    await chat.type("/super Raise VALUE")
    assert workers.allowed is person
    assert len(chat.asked) == person


async def test_an_answer_covers_only_a_request_that_was_shown(repo: Path) -> None:
    chat = _Chat(repo, [], _FakeWorkers())
    threads = chat.runtime._chat_threads()
    item = await threads.service.start_thread(repo, title="One", instructions="Do it.")
    await threads.service.wait(repo, timeout_seconds=60)
    assert "See the request first" in await threads.command(f"{item['id']} allow")
    await threads.aclose()


async def test_threads_command_explains_itself(repo: Path) -> None:
    chat = _Chat(repo, [], _FakeWorkers())
    await chat.type("/super", "/threads", "/threads zzz")
    assert "Usage: /super <request>" in chat.text
    assert "No threads yet." in chat.text
    assert "No thread zzz." in chat.text

    threads = _Chat(repo, [], _FakeWorkers()).runtime._chat_threads()
    item = await threads.service.start_thread(repo, title="One", instructions="Do it.")
    await threads.service.wait(repo, timeout_seconds=60)
    assert "Usage:" in await threads.command(f"{item['id']} explode")
    assert "One" in await threads.command("")
    await threads.aclose()


async def test_workers_use_the_chats_settings(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[ForgeConfig] = []

    class _StopError(Exception):
        pass

    def _build(_root: Any, _ledger: Any, cfg: ForgeConfig, **_kwargs: Any) -> Any:
        built.append(cfg)
        raise _StopError

    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_runtime.build_super_dispatcher", _build
    )
    cfg = ForgeConfig()
    cfg.sandbox.backend = "docker"
    request = DispatchRequest(root=repo, model="picked", network="registries")
    with pytest.raises(_StopError):
        await run_admitted_tickets(request, config=cfg)
    assert built[0].sandbox.backend == "docker"
    assert built[0].agent.default_model == "picked"
    assert built[0].super_agent.thread_network == "registries"
    assert cfg.agent.default_model != "picked"


def test_super_agent_answers_are_kept_apart_from_the_agents() -> None:
    dev = DevSession(repo_path="/r")
    dev.metadata["acp"] = {"permission_level": "auto", "allowed_categories": ["a"]}
    keep_supervisor_categories(dev, {"network"})
    assert supervisor_categories(dev) == {"network"}
    assert dev.metadata["acp"]["allowed_categories"] == ["a"]


def test_a_prompt_saved_by_an_older_version_is_still_the_super_agents() -> None:
    dev = DevSession(repo_path="/r")
    old = "You are the Super-Agent in Agent Forge Studio. You talk with the user"
    dev.messages = [Message(role=Role.SYSTEM, content=old)]
    assert has_supervisor_prompt(dev)


def test_status_marks_reach_the_terminal() -> None:
    from agent_forge.cli import chat as cli_chat

    line = "  [thread tkt-1] [ready, checked] Raise VALUE"
    with cli_chat.console.capture() as shown:
        cli_chat._print_status(line)
    assert shown.get().rstrip() == line
