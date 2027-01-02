"""A hosted service for test_service_conversations.py that is killed during a turn.

Usage: ``python killed_service.py <folder> <start|continue>``. ``start`` writes
``new.txt`` and then kills its own process inside the next command. ``continue``
starts the service again, sends a message, and prints ``RESULT`` and JSON.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from unittest.mock import patch

import httpx

from agent_forge.config import ForgeConfig, ServiceSettings
from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply
from agent_forge_cloud.service import conversations
from agent_forge_cloud.service.app import create_app

BASE = "/v1/conversations"
CLIENTS = """
[clients.alice]
api_key_env = "ALICE_KEY"
allowed_profiles = ["general"]
allowed_report_schemas = []
allowed_source_kinds = ["local_path"]
allow_local_path = true
allow_conversations = true
max_conversations = 2
max_active_runs = 1
max_runs_per_day = 3
"""


async def main(root: Path, phase: str) -> None:
    if phase == "start":
        (root / "source").mkdir()
        (root / "source" / "keep.txt").write_text("one\n", encoding="utf-8")
        (root / "clients.toml").write_text(CLIENTS, encoding="utf-8")
        steps = [
            call("write_file", path="new.txt", content="hello\n"),
            call("run_shell", command=f"kill -{signal.SIGKILL.value} {os.getpid()}"),
        ]
    else:
        steps = [reply("went on")]
    model = ScriptedModel(steps)
    settings = ServiceSettings(
        root_dir=str(root / "service"),
        auth_enabled=True,
        clients_path=str(root / "clients.toml"),
        allow_local_path_sources=True,
    )
    app = create_app(config=ForgeConfig(service=settings))
    with (
        patch.object(conversations, "create_sandbox", FolderSandbox),
        patch.object(conversations, "create_provider", lambda *_a, **_k: model),
    ):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Agent-Forge-API-Key": "alice-key"},
            ) as http,
        ):
            noted = root / "conversation"
            if phase == "start":
                opened = await http.post(
                    BASE,
                    json={
                        "client": {"name": "app", "request_id": "r1"},
                        "profile": {"id": "general"},
                        "source": {"kind": "local_path", "uri": str(root / "source")},
                    },
                )
                noted.write_text(opened.json()["conversation_id"], encoding="utf-8")
            cid = noted.read_text(encoding="utf-8")
            message = "write new.txt" if phase == "start" else "go on"
            (await http.post(f"{BASE}/{cid}/turns", json={"message": message})).raise_for_status()
            live = app.state.service._conversations._live[cid]
            assert live.task is not None
            await live.task
            turns = (await http.get(f"{BASE}/{cid}")).json()["turns"]
            result = {
                "turns": [(turn["message"], turn["status"]) for turn in turns],
                "recorded": [turn.state for turn in live.session.turns],
                "sent": [f"{m.role.value}: {m.content}" for m in model.requests[-1]],
            }
            print("RESULT " + json.dumps(result))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2]))
