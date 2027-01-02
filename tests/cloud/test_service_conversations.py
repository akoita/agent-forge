"""Hosted conversations: turns, approvals, ownership and limits over real HTTP routes (RFC 014)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from waiting import polling

from agent_forge.agent.open_calls import UNFINISHED_STEP_TEXT
from agent_forge.config import ForgeConfig, ServiceSettings
from agent_forge.testing import FolderSandbox, ScriptedModel, Step, call, reply
from agent_forge_cloud.service import conversations as module
from agent_forge_cloud.service.app import create_app
from agent_forge_cloud.service.client import HostedServiceClient, HostedServiceClientError
from agent_forge_cloud.service.conversation_models import ConversationRequest

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

ALICE = {"X-Agent-Forge-API-Key": "alice-key"}
BOB = {"X-Agent-Forge-API-Key": "bob-key"}
CAROL = {"X-Agent-Forge-API-Key": "carol-key"}
BASE = "/v1/conversations"


class Hosted:
    """One service with a scripted model, and the calls a client makes."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.model = ScriptedModel([])
        self.settings: dict[str, Any] = {}
        self.http: httpx.AsyncClient
        self.source = root / "source"
        self.source.mkdir()
        (self.source / "keep.txt").write_text("one\n", encoding="utf-8")
        (self.source / "old.txt").write_text("old\n", encoding="utf-8")
        clients = "".join(
            f"""
[clients.{name}]
api_key_env = "{name.upper()}_KEY"
allowed_profiles = ["general"]
allowed_report_schemas = []
allowed_source_kinds = ["local_path"]
allow_local_path = true
allow_conversations = {allowed}
max_conversations = 2
max_active_runs = 1
max_runs_per_day = 3
"""
            for name, allowed in (("alice", "true"), ("bob", "true"), ("carol", "false"))
        )
        (root / "clients.toml").write_text(clients, encoding="utf-8")
        for name in ("alice", "bob", "carol"):
            monkeypatch.setenv(f"{name.upper()}_KEY", f"{name}-key")
        monkeypatch.setenv("GEMINI_API_KEY", "unused")
        monkeypatch.setattr(module, "create_sandbox", FolderSandbox)
        monkeypatch.setattr(module, "create_provider", lambda *_a, **_k: self.model)

    @asynccontextmanager
    async def run(self, *steps: Step) -> AsyncIterator[Hosted]:
        self.model = ScriptedModel(list(steps))
        settings = {
            "root_dir": str(self.root / "service"),
            "auth_enabled": True,
            "clients_path": str(self.root / "clients.toml"),
            "allow_local_path_sources": True,
            **self.settings,
        }
        app = create_app(
            config=ForgeConfig(service=ServiceSettings(**settings)),
            runs_dir=self.root / "runs",
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test", headers=ALICE
            ) as http,
        ):
            self.http = http
            self.service = app.state.service
            yield self

    async def open(self, level: str = "boundary", **kwargs: Any) -> httpx.Response:
        return await self.http.post(
            BASE,
            json={
                "client": {"name": "app", "request_id": "r1"},
                "profile": {"id": "general"},
                "source": {"kind": "local_path", "uri": str(self.source)},
                "access_level": level,
            },
            **kwargs,
        )

    async def opened(self, level: str = "boundary") -> str:
        response = await self.open(level)
        assert response.status_code == 201, response.text
        return f"{BASE}/{response.json()['conversation_id']}"

    async def say(self, url: str, message: str) -> None:
        response = await self.http.post(f"{url}/turns", json={"message": message})
        assert response.status_code == 202, response.text

    async def until(self, url: str, *statuses: str) -> dict[str, Any]:
        for _ in polling():
            state: dict[str, Any] = (await self.http.get(url)).json()
            if state["turns"][-1]["status"] in statuses:
                return state
            await asyncio.sleep(0.02)
        raise AssertionError(state)

    def events(self) -> list[dict[str, Any]]:
        log = next((self.root / "service").glob("*/events.jsonl"))
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def hosted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Hosted:
    return Hosted(tmp_path, monkeypatch)


REMOVE = {"command": "rm old.txt"}


async def test_two_turns_share_the_folder_and_the_conversation(hosted: Hosted) -> None:
    async with hosted.run(
        call("write_file", path="new.txt", content="hello\n"),
        reply("Wrote it."),
        call("run_shell", command="cat new.txt"),
        reply("It says hello."),
    ) as h:
        url = await h.opened()
        await h.say(url, "write new.txt")
        first = await h.until(url, "completed", "failed")
        assert first["turns"][0]["reply"] == "Wrote it.", first
        await h.say(url, "what does it say?")
        state = await h.until(url, "completed", "failed")
        assert [turn["reply"] for turn in state["turns"]] == ["Wrote it.", "It says hello."]

        receipt = (await h.http.get(f"{url}/turns/1/receipt")).json()
        assert [item["path"] for item in receipt["files"]] == ["new.txt"]
        patch = (await h.http.get(f"{url}/diff")).json()["patch"]
        assert "+++ b/new.txt" in patch
        assert "+hello" in patch
    # The client's own folder is never the one the agent works in.
    assert not (hosted.source / "new.txt").exists()


@pytest.mark.parametrize("decision", ["allow", "deny"])
async def test_a_person_decides_a_destructive_command(hosted: Hosted, decision: str) -> None:
    async with hosted.run(call("run_shell", **REMOVE), reply("done")) as h:
        url = await h.opened()
        await h.say(url, "remove old.txt")
        state = await h.until(url, "waiting_for_approval")
        (pending,) = state["pending_approvals"]
        assert pending["arguments"]["command"] == "rm old.txt"
        answer_url = f"{url}/approvals/{pending['approval_id']}"

        wrong = await h.http.post(answer_url, json={"decision": "allow", "digest": "0" * 64})
        assert (wrong.status_code, wrong.json()["detail"]) == (409, "digest_mismatch")
        answer = {"decision": decision, "digest": pending["digest"]}
        assert (await h.http.post(answer_url, json=answer)).status_code == 200
        again = await h.http.post(answer_url, json={**answer, "decision": "allow"})
        assert (again.status_code, again.json()["detail"]) == (409, "approval_not_pending")

        await h.until(url, "completed")
        patch = (await h.http.get(f"{url}/diff")).json()["patch"]
        assert ("deleted file" in patch) is (decision == "allow")
        logged = [event["event"] for event in h.events() if "approval" in event["event"]]
        assert logged == [
            "conversation.approval_requested",
            "conversation.approval_mismatch",
            f"conversation.approval_{decision}",
        ]
        assert "rm old.txt" not in json.dumps(h.events())


async def test_silence_refuses(hosted: Hosted) -> None:
    hosted.settings["approval_timeout_seconds"] = 0.1
    async with hosted.run(call("run_shell", **REMOVE), reply("not allowed")) as h:
        url = await h.opened()
        await h.say(url, "remove old.txt")
        state = await h.until(url, "completed")
        assert state["pending_approvals"] == []
        assert (await h.http.get(f"{url}/diff")).json()["patch"] == ""


async def test_review_asks_before_an_edit(hosted: Hosted) -> None:
    async with hosted.run(call("write_file", path="new.txt", content="x"), reply("ok")) as h:
        url = await h.opened("review")
        await h.say(url, "write")
        state = await h.until(url, "waiting_for_approval")
        assert state["pending_approvals"][0]["tool"] == "write_file"
        cancelled = await h.http.post(f"{url}/turns/1/cancel")
        assert cancelled.json()["status"] == "cancelled"
        assert (await h.http.get(f"{url}/diff")).json()["patch"] == ""


async def test_what_leaves_the_sandbox_is_refused_without_asking(hosted: Hosted) -> None:
    async with hosted.run(
        call("run_shell", command="git push --force origin main"),
        call("write_file", path=".vscode/tasks.json", content="{}"),
        reply("could not"),
    ) as h:
        url = await h.opened()
        await h.say(url, "push")
        await h.until(url, "completed")
        refused = [e["reason"] for e in h.events() if e["event"].endswith("approval_refused")]
        assert refused == ["git_force_push", "protected_path_write"]
    names = {tool.name for tool in module.conversation_tools().list_definitions()}
    assert not names & {"git_push", "create_pr", "request_sandbox_permission"}


async def test_only_allowed_clients_and_only_their_own(hosted: Hosted) -> None:
    async with hosted.run(reply("hi")) as h:
        assert (await h.open(headers=CAROL)).status_code == 403
        assert (await h.open(headers={"X-Agent-Forge-API-Key": "nope"})).status_code == 401
        assert (await h.open("full")).status_code == 422
        url = await h.opened()
        await h.say(url, "hi")
        await h.until(url, "completed")
        for method, path, body in (
            ("GET", "", None),
            ("DELETE", "", None),
            ("GET", "/diff", None),
            ("GET", "/turns/1/receipt", None),
            ("POST", "/turns/1/cancel", None),
            ("POST", "/turns", {"message": "x"}),
            ("POST", "/approvals/a", {"decision": "allow", "digest": "0" * 64}),
        ):
            response = await h.http.request(method, url + path, json=body, headers=BOB)
            assert response.status_code == 404, path
        assert (await h.http.get(url)).status_code == 200


async def test_without_api_keys_there_are_no_conversations(hosted: Hosted) -> None:
    hosted.settings["auth_enabled"] = False
    async with hosted.run() as h:
        assert (await h.open()).status_code == 403


async def test_limits(hosted: Hosted) -> None:
    async with hosted.run(call("run_shell", **REMOVE), reply("a"), reply("b"), reply("c")) as h:
        url, other = await h.opened(), await h.opened()
        assert (await h.open()).status_code == 429
        await h.say(url, "one")
        await h.until(url, "waiting_for_approval")
        same = await h.http.post(f"{url}/turns", json={"message": "x"})
        assert (same.status_code, same.json()["detail"]) == (409, "turn_running")
        busy = await h.http.post(f"{other}/turns", json={"message": "x"})
        assert busy.status_code == 429
        # Deleting ends the turn, but the day's count stays.
        folder = next((h.root / "service" / "sources").glob("conv_*"))
        assert (await h.http.delete(url)).status_code == 204
        assert (await h.http.get(url)).status_code == 404
        assert len(list(folder.parent.glob("conv_*"))) == 1
        for message in ("two", "three"):
            await h.say(other, message)
            await h.until(other, "completed")
        over = await h.http.post(f"{other}/turns", json={"message": "four"})
        assert over.status_code == 429


async def test_a_restart_interrupts_the_turn_and_keeps_the_conversation(hosted: Hosted) -> None:
    async with hosted.run(reply("first"), call("run_shell", **REMOVE)) as h:
        url = await h.opened()
        await h.say(url, "hi")
        await h.until(url, "completed")
        await h.say(url, "remove old.txt")
        await h.until(url, "waiting_for_approval")
    async with hosted.run(reply("still here")) as h:
        state = (await h.http.get(url)).json()
        assert [turn["status"] for turn in state["turns"]] == ["completed", "interrupted"]
        assert state["pending_approvals"] == []
        assert (await h.http.get(f"{url}/diff")).json()["patch"] == ""
        await h.say(url, "and now?")
        state = await h.until(url, "completed", "failed")
        assert state["turns"][-1]["reply"] == "still here"


@pytest.mark.parametrize("ending", ["restart", "cancel"])
async def test_a_stopped_turn_keeps_its_finished_steps(hosted: Hosted, ending: str) -> None:
    write = call("write_file", path="new.txt", content="hello\n")
    async with hosted.run(write, call("run_shell", **REMOVE), reply("went on")) as h:
        url = await h.opened()
        await h.say(url, "write new.txt, then remove old.txt")
        await h.until(url, "waiting_for_approval")
        if ending == "cancel":
            turn = (await h.http.post(f"{url}/turns/1/cancel")).json()
            assert turn["status"] == "cancelled"
            await h.say(url, "go on")
            await h.until(url, "completed", "failed")
    if ending == "restart":
        async with hosted.run(reply("went on")) as h:
            assert (await h.http.get(url)).json()["turns"][0]["status"] == "interrupted"
            await h.say(url, "go on")
            await h.until(url, "completed", "failed")
    sent = [(message.role.value, message.content) for message in hosted.model.requests[-1]]
    assert sent[-1] == ("user", "go on")
    assert [text for role, text in sent if role == "user"][0].startswith("write new.txt")
    results = [text for role, text in sent if role == "tool"]
    assert len(results) == 2
    assert "new.txt" in results[0]


@pytest.mark.skipif(sys.platform == "win32", reason="needs SIGKILL")
def test_a_killed_service_keeps_the_finished_steps(tmp_path: Path) -> None:
    program = Path(__file__).parent / "programs" / "killed_service.py"
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_FORGE_")}
    env |= {
        "HOME": str(tmp_path / "home"),
        "ALICE_KEY": "alice-key",
        "GEMINI_API_KEY": "unused",
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    command = [sys.executable, str(program), str(tmp_path)]
    first = subprocess.run(  # noqa: S603
        [*command, "start"], env=env, capture_output=True, text=True, timeout=60
    )
    assert first.returncode == -signal.SIGKILL, first.stderr
    second = subprocess.run(  # noqa: S603
        [*command, "continue"], env=env, capture_output=True, text=True, timeout=60
    )
    assert second.returncode == 0, second.stderr
    line = next(line for line in second.stdout.splitlines() if line.startswith("RESULT "))
    result = json.loads(line.removeprefix("RESULT "))
    assert result["turns"] == [["write new.txt", "interrupted"], ["go on", "completed"]]
    assert result["recorded"] == ["interrupted", "completed"]
    assert result["sent"][-1] == "user: go on"
    assert "user: write new.txt" in result["sent"]
    assert f"tool: {UNFINISHED_STEP_TEXT}" in result["sent"]
    assert any(text.startswith("tool: ") and "new.txt" in text for text in result["sent"])


async def test_the_python_client(hosted: Hosted) -> None:
    async with hosted.run(call("run_shell", **REMOVE), reply("removed"), reply("unused")) as h:
        client = HostedServiceClient(
            base_url="http://test", api_key="alice-key", http_client=h.http
        )
        opened = await client.create_conversation(
            ConversationRequest.model_validate(
                {
                    "client": {"name": "app", "request_id": "r1"},
                    "profile": {"id": "general"},
                    "source": {"kind": "local_path", "uri": str(h.source)},
                }
            )
        )
        cid = opened.conversation_id
        await client.send_message(cid, "remove old.txt")
        await h.until(f"{BASE}/{cid}", "waiting_for_approval")
        (pending,) = (await client.get_conversation(cid)).pending_approvals
        await client.answer_approval(cid, pending, allow=True)
        await h.until(f"{BASE}/{cid}", "completed")
        assert (await client.get_turn_receipt(cid, 1)).commands[0].command == "rm old.txt"
        assert "deleted file" in (await client.get_conversation_diff(cid)).patch
        h.model = ScriptedModel([call("run_shell", command="rm keep.txt")])
        await client.send_message(cid, "again")
        assert (await client.cancel_turn(cid, 2)).status == "cancelled"
        await client.delete_conversation(cid)
        with pytest.raises(HostedServiceClientError) as error:
            await client.get_conversation(cid)
        assert error.value.status_code == 404


async def test_a_turn_stopped_before_it_starts_still_ends(hosted: Hosted) -> None:
    async with hosted.run(reply("unused")) as h:
        url = await h.opened()
        service = h.service._conversations
        cid = url.rsplit("/", 1)[1]
        turn = service.start_turn(cid, "hi", {"x-agent-forge-api-key": "alice-key"}, None)
        await service._stop_turn(service._live[cid], "cancelled")
        assert turn.status == "cancelled"
        assert turn.completed_at is not None
