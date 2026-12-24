"""Two connections follow one session through the hub (RFC-018, #873)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.acp import ACPServer
from agent_forge.acp.server_shared import TURN_NOTIFICATION, running_turns
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import SessionStore
from agent_forge.llm.base import Message, Role
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.orchestration.session_hub import SessionHub

if TYPE_CHECKING:
    from pathlib import Path


class _Client:
    """One connection: its own server object on the shared hub."""

    def __init__(self, bridge: _Bridge) -> None:
        self._lines: asyncio.Queue[bytes] = asyncio.Queue()
        self._buffer = bytearray()
        self.received: list[dict[str, Any]] = []
        self._arrived = asyncio.Event()
        self._next_id = 0
        self.server = ACPServer(
            approval_mode="auto",
            run_executor=bridge.run,
            session_store=bridge.store,
        )
        self.server.share_session_hub(bridge.hub)
        self.task = asyncio.create_task(self.server.serve(self, self))

    async def readline(self) -> bytes:
        return await self._lines.get()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            self.received.append(json.loads(line))
        self._arrived.set()

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def send(self, method: str, params: dict[str, Any]) -> int:
        self._next_id += 1
        frame = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}
        self._lines.put_nowait((json.dumps(frame) + "\n").encode())
        return self._next_id

    async def reply(self, req_id: int) -> dict[str, Any]:
        async def _wait() -> dict[str, Any]:
            while True:
                for message in self.received:
                    if message.get("id") == req_id and "method" not in message:
                        return message
                self._arrived.clear()
                await self._arrived.wait()

        return await asyncio.wait_for(_wait(), timeout=5)

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self.reply(self.send(method, params))

    async def close(self) -> None:
        self._lines.put_nowait(b"")
        await asyncio.wait_for(self.task, timeout=5)

    def events(self) -> list[tuple[int, str]]:
        """The numbered session events this connection got: (seq, what)."""
        out: list[tuple[int, str]] = []
        for message in self.received:
            params = message.get("params") or {}
            seq = (params.get("_meta") or {}).get("agentForge", {}).get("seq")
            if seq is None:
                continue
            if message["method"] == TURN_NOTIFICATION:
                out.append((seq, f"turn:{params['state']}"))
                continue
            update = params.get("update") or {}
            text = (update.get("content") or {}).get("text", "")
            out.append((seq, f"{update.get('sessionUpdate')}:{text}"))
        return out


class _Bridge:
    """What one Studio bridge shares between its connections, with a scripted model."""

    def __init__(self, tmp_path: Path) -> None:
        self.hub = SessionHub()
        self.store = SessionStore(tmp_path / "sessions")
        self.go_on = asyncio.Event()
        self.started = asyncio.Event()

    async def run(
        self,
        session: Any,
        prompt_text: str,
        cfg: Any,
        agent_cfg: AgentConfig,
        bus: EventBus,
        gate: Any,
        token: Any,
    ) -> AgentRun:
        async def say(text: str) -> None:
            await bus.publish(
                Event(
                    type=EventType.ASSISTANT_DELTA,
                    run_id="run-1",
                    timestamp=datetime.now(UTC),
                    data={"delta": text},
                )
            )

        await say("first ")
        self.started.set()
        while not self.go_on.is_set() and not token.is_cancelled:
            await asyncio.sleep(0.01)
        await say("second")
        return AgentRun(
            id="run-1",
            task=prompt_text,
            repo_path=session.cwd,
            config=AgentConfig(),
            state=RunState.CANCELLED if token.is_cancelled else RunState.COMPLETED,
            messages=[Message(role=Role.ASSISTANT, content="first second")],
        )


def _prompt(session_id: str, text: str) -> dict[str, Any]:
    return {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]}


def _stream(reply: dict[str, Any]) -> dict[str, Any]:
    return reply["result"]["_meta"]["agentForge"]["stream"]


async def _session_of_two(bridge: _Bridge, tmp_path: Path) -> tuple[_Client, _Client, str]:
    ana, ben = _Client(bridge), _Client(bridge)
    created = await ana.call("session/new", {"cwd": str(tmp_path)})
    session_id = created["result"]["sessionId"]
    loaded = await ben.call("session/load", {"sessionId": session_id})
    assert _stream(loaded)["epoch"] == _stream(created)["epoch"]
    return ana, ben, session_id


async def test_concurrent_prompts_run_one_turn_and_both_clients_converge(
    tmp_path: Path,
) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)

    sent = {
        ana: ana.send("session/prompt", _prompt(session_id, "from Ana")),
        ben: ben.send("session/prompt", _prompt(session_id, "from Ben")),
    }
    await bridge.started.wait()
    assert running_turns(bridge.hub) == 1
    bridge.go_on.set()
    replies = {client: await client.reply(req_id) for client, req_id in sent.items()}
    # Whichever prompt the bridge read first runs; the other is refused, not queued.
    driver, other = (ana, ben) if "result" in replies[ana] else (ben, ana)
    text = "from Ana" if driver is ana else "from Ben"
    assert replies[driver]["result"]["stopReason"] == "end_turn"
    assert replies[other]["error"]["data"]["agentForge"]["error"]["code"] == "busy"
    await ana.close()
    await ben.close()

    mine, theirs = driver.events(), other.events()
    assert [seq for seq, _ in theirs] == sorted(seq for seq, _ in theirs)
    # The other sees the prompt and the turn's start and end; the driver knows them.
    own = [f"user_message_chunk:{text}", "turn:started", "turn:ended"]
    assert [e for e in theirs if e[1] not in own] == mine
    assert [what for _, what in theirs if what in own] == own
    assert "agent_message_chunk:first " in [what for _, what in mine]
    # One stored turn: the refused prompt left nothing behind.
    assert [turn.prompt for turn in bridge.store.load(session_id).turns] == [text]


async def test_a_late_joiner_sees_the_running_turn_from_its_start(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)
    first = ana.send("session/prompt", _prompt(session_id, "build it"))
    await bridge.started.wait()

    cy = _Client(bridge)
    loaded = await cy.call("session/load", {"sessionId": session_id})
    assert _stream(loaded)["turnRunning"] is True
    bridge.go_on.set()
    await ana.reply(first)
    for client in (ana, ben, cy):
        await client.close()

    assert cy.events() == ben.events()
    assert cy.events()[0][1] == "user_message_chunk:build it"


async def test_the_turn_goes_on_when_the_one_who_started_it_leaves(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)
    ana.send("session/prompt", _prompt(session_id, "long job"))
    await bridge.started.wait()

    await ana.close()
    assert running_turns(bridge.hub) == 1
    bridge.go_on.set()
    for _ in range(200):
        if running_turns(bridge.hub) == 0:
            break
        await asyncio.sleep(0.01)
    await ben.close()

    ended = [m for m in ben.received if m.get("method") == TURN_NOTIFICATION][-1]["params"]
    assert ended["state"] == "ended"
    assert ended["stopReason"] == "end_turn"
    assert "agent_message_chunk:second" in [what for _, what in ben.events()]
    assert bridge.store.load(session_id).turns[-1].state == "completed"
    # The last follower left: the bridge lets the session go.
    assert session_id not in bridge.hub.states


async def test_the_turn_is_stopped_when_the_last_follower_leaves(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)
    ana.send("session/prompt", _prompt(session_id, "long job"))
    await bridge.started.wait()

    await ben.close()
    await ana.close()

    assert running_turns(bridge.hub) == 0
    assert bridge.store.load(session_id).turns[-1].state == "cancelled"


async def test_any_connection_can_stop_the_turn(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)
    first = ana.send("session/prompt", _prompt(session_id, "long job"))
    await bridge.started.wait()

    ben.send("session/cancel", {"sessionId": session_id})
    stopped = await ana.reply(first)
    await ana.close()
    await ben.close()

    assert stopped["result"]["stopReason"] == "cancelled"
    assert ben.events()[-1][1] == "turn:ended"


async def test_a_connection_that_comes_back_gets_only_what_it_missed(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)
    first = ana.send("session/prompt", _prompt(session_id, "go"))
    await bridge.started.wait()
    for _ in range(100):
        if "agent_message_chunk:first " in [what for _, what in ben.events()]:
            break
        await asyncio.sleep(0.01)
    epoch = bridge.hub.position(session_id).epoch
    last_seen = ben.events()[-1][0]
    await ben.close()

    bridge.go_on.set()
    await ana.reply(first)
    back = _Client(bridge)
    resume = {"epoch": epoch, "afterSeq": last_seen}
    loaded = await back.call(
        "session/load", {"sessionId": session_id, "_meta": {"agentForge": {"resume": resume}}}
    )
    await back.close()
    await ana.close()

    assert _stream(loaded)["resumed"] is True
    assert [what for _, what in back.events()] == ["agent_message_chunk:second", "turn:ended"]
    # Nothing twice and nothing lost across the drop.
    seqs = [seq for seq, _ in ben.events() + back.events()]
    assert seqs == list(range(1, len(seqs) + 1))


async def test_a_stale_resume_falls_back_to_a_full_replay(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    ana, ben, session_id = await _session_of_two(bridge, tmp_path)
    bridge.go_on.set()
    await ana.call("session/prompt", _prompt(session_id, "hello"))
    await ben.close()

    back = _Client(bridge)
    resume = {"epoch": "from-before-a-restart", "afterSeq": 2}
    loaded = await back.call(
        "session/load", {"sessionId": session_id, "_meta": {"agentForge": {"resume": resume}}}
    )
    await back.close()
    await ana.close()

    assert _stream(loaded)["resumed"] is False
    replayed = [
        m["params"]["update"]["content"]["text"]
        for m in back.received
        if m.get("method") == "session/update" and "content" in m["params"]["update"]
    ]
    assert replayed[:2] == ["hello", "first second"]
