"""A program for test_cut_turn.py to kill: it runs one turn, or continues after the kill.

Usage: ``python cut_turn_program.py <chat|super|acp|sdk|thread|retry> <start|continue> <folder>``.
``start`` writes ``kept.txt`` and then hangs in a command. ``continue`` prints
one line of JSON with what is shown after a restart and what the model is sent.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

from agent_forge import Agent
from agent_forge.acp import ACPServer
from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.super_agent.super_dispatch import run_admitted_tickets
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply
from agent_forge.tools import create_default_registry

HANG = "touch hanging.txt; sleep 600"
FIRST = [call("write_file", path="kept.txt", content="kept\n"), call("run_shell", command=HANG)]


def _sent(model: ScriptedModel) -> list[str]:
    """Every message of the model's last request."""
    return [f"{message.role.value}: {message.content}" for message in model.requests[-1]]


async def _think_forever(_messages: Any) -> Any:
    Path("hanging.txt").touch()
    await asyncio.sleep(600)


async def _chat(phase: str, folder: Path, *, super_agent: bool) -> dict[str, Any]:
    store = SessionStore()
    if phase == "start":
        session = DevSession(repo_path=str(folder), id="cut-chat")
        script = [call("list_threads"), _think_forever] if super_agent else FIRST
        lines = ["/super list the threads" if super_agent else "Write the file"]
    else:
        session = store.load("cut-chat")
        script, lines = [reply("continued")], ["Go on"]
    model = ScriptedModel(script)
    runtime = ChatSessionRuntime(
        ForgeConfig(),
        session,
        store,
        sandbox_factory=FolderSandbox.factory,
        provider_factory=lambda _c, _p, _k: model,
        tools_factory=lambda: create_default_registry(load_plugins=False),
        api_key_resolver=lambda _c, _p: "k",
    )
    typed = iter([*lines, "/exit"])
    printed: list[str] = []
    await run_chat_repl(runtime, input_fn=lambda _p: next(typed), output_fn=printed.append)
    turns = [(turn.prompt, turn.state) for turn in session.turns]
    roles = session.metadata.get("turn_roles")
    return {"shown": printed, "sent": _sent(model), "turns": turns, "roles": roles}


class _Client:
    """The editor's side of the bridge, in the same process."""

    def __init__(self, model: ScriptedModel) -> None:
        self._lines: asyncio.Queue[bytes] = asyncio.Queue()
        self._answers: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.updates: list[dict[str, Any]] = []
        self._server = ACPServer(
            config=ForgeConfig(),
            approval_mode="auto",
            session_store=SessionStore(),
            sandbox_factory=FolderSandbox.factory,
            provider_factory=lambda *_a, **_k: model,
            tools_factory=lambda: create_default_registry(load_plugins=False),
        )
        self._task = asyncio.create_task(self._server.serve(self, self))

    async def readline(self) -> bytes:
        return await self._lines.get()

    def write(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            frame = json.loads(line)
            if frame.get("method") == "session/update":
                self.updates.append(frame["params"]["update"])
            elif "id" in frame:
                self._answers.put_nowait(frame)

    async def drain(self) -> None: ...

    def close(self) -> None: ...

    async def ask(self, method: str, **params: Any) -> dict[str, Any]:
        request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        await self._lines.put(json.dumps(request).encode() + b"\n")
        answer = await self._answers.get()
        assert "error" not in answer, answer
        return dict(answer["result"])

    async def end(self) -> None:
        await self._lines.put(b"")
        await self._task


async def _acp(phase: str, folder: Path) -> dict[str, Any]:
    model = ScriptedModel(FIRST if phase == "start" else [reply("continued")])
    client = _Client(model)
    await client.ask("initialize")
    if phase == "start":
        made = await client.ask("session/new", cwd=str(folder))
        session_id = made["sessionId"]
        (folder.parent / "session-id").write_text(session_id, encoding="utf-8")
        text = "Write the file"
    else:
        session_id = (folder.parent / "session-id").read_text(encoding="utf-8")
        await client.ask("session/load", sessionId=session_id, cwd=str(folder))
        text = "Go on"
    replayed = list(client.updates)
    prompt = [{"type": "text", "text": text}]
    await client.ask("session/prompt", sessionId=session_id, prompt=prompt)
    listed = await client.ask("_agentforge/checkpoints/list", sessionId=session_id)
    await client.end()
    turns = [(t.prompt, t.state) for t in SessionStore().load(session_id).turns]
    return {
        "shown": replayed,
        "sent": _sent(model),
        "turns": turns,
        "checkpoints": listed["checkpoints"],
    }


async def _sdk(phase: str, folder: Path) -> dict[str, Any]:
    model = ScriptedModel(FIRST if phase == "start" else [reply("continued")])
    agent = Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=5,
    )
    noted = folder.parent / "session-id"
    if phase == "start":
        chat = agent.session(repo=folder)
        noted.write_text(chat.id, encoding="utf-8")
        await chat.send("Write the file")
    chat = agent.session(resume=noted.read_text(encoding="utf-8"))
    shown = [(turn.prompt, turn.state) for turn in chat.turns]
    await chat.send("Go on")
    turns = [(turn.prompt, turn.state) for turn in chat.turns]
    return {"shown": shown, "sent": _sent(model), "turns": turns}


async def _thread(phase: str, folder: Path, *, retry: bool) -> dict[str, Any]:
    done = [call("write_file", path="more.txt", content="more\n"), reply("Finished.")]
    model = ScriptedModel(FIRST if phase == "start" else done)
    config = ForgeConfig()
    os.environ["GEMINI_API_KEY"] = "not-a-key"  # checked, never sent: the model is scripted

    async def _dispatch(request: Any) -> Any:
        return await run_admitted_tickets(request, config=config)

    with (
        patch(
            "agent_forge.orchestration.super_agent_runtime.create_provider", lambda *_a, **_k: model
        ),
        patch("agent_forge.sandbox.factory.create_sandbox", FolderSandbox.factory),
    ):
        service = ThreadService(dispatch_fn=_dispatch, session_store=SessionStore())
        if phase == "start":
            await service.start_thread(folder, title="Write", instructions="Write the file.")
            await asyncio.sleep(600)
        (cut,) = service.list_threads(folder)
        shown = await asyncio.to_thread(service.detail, folder, cut["id"])
        if retry:
            follow = await service.retry_thread(folder, cut["id"])
        else:
            follow = await service.message_thread(folder, cut["id"], "Go on")
        await service.wait(folder, ticket_ids=[follow["id"]], timeout_seconds=30)
        after = await asyncio.to_thread(service.detail, folder, follow["id"])
    return {"shown": shown, "sent": _sent(model), "after": after}


async def _main() -> None:
    kind, phase, folder = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    if kind == "acp":
        result = await _acp(phase, folder)
    elif kind == "sdk":
        result = await _sdk(phase, folder)
    elif kind in ("thread", "retry"):
        result = await _thread(phase, folder, retry=kind == "retry")
    else:
        result = await _chat(phase, folder, super_agent=kind == "super")
    print("RESULT " + json.dumps(result, default=str))


if __name__ == "__main__":
    asyncio.run(_main())
