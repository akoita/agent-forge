"""Image input: ACP image blocks through the runner to each provider's wire format."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.acp.protocol import (
    IMAGE_ONLY_PROMPT_TEXT,
    MAX_PROMPT_IMAGE_BYTES,
    MAX_PROMPT_IMAGES,
    PromptImageError,
    build_agent_capabilities,
    extract_prompt_images,
)
from agent_forge.agent.context import estimate_messages_tokens
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import deserialize_message, serialize_message
from agent_forge.agent.runner import ImageInputUnsupportedError, _ensure_image_support
from agent_forge.agent.session import DevSession
from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import ImageContent, LLMProvider, Message, Role
from agent_forge.llm.capabilities import ProviderCapabilities, resolve_capabilities
from agent_forge.llm.gemini import GeminiProvider
from agent_forge.llm.openai import OpenAIProvider

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import EventBus

PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
IMAGE = ImageContent(mime_type="image/png", data=PNG_B64)


def _image_block(data: str = PNG_B64, mime: str = "image/png") -> dict[str, Any]:
    return {"type": "image", "mimeType": mime, "data": data}


class TestExtractPromptImages:
    def test_returns_valid_inline_images_and_ignores_other_blocks(self) -> None:
        images = extract_prompt_images([{"type": "text", "text": "hi"}, _image_block()])
        assert images == [IMAGE]

    def test_advertises_image_prompt_capability(self) -> None:
        assert build_agent_capabilities()["promptCapabilities"]["image"] is True

    @pytest.mark.parametrize(
        ("block", "message"),
        [
            ({"type": "image", "mimeType": "image/png", "uri": "file:///x.png"}, "inline"),
            (_image_block(mime="image/svg+xml"), "Unsupported image type"),
            (_image_block(data="not base64!!"), "not valid base64"),
        ],
    )
    def test_rejects_malformed_images(self, block: dict[str, Any], message: str) -> None:
        with pytest.raises(PromptImageError, match=message):
            extract_prompt_images([block])

    def test_rejects_oversized_image(self) -> None:
        big = base64.b64encode(b"\0" * (MAX_PROMPT_IMAGE_BYTES + 1)).decode()
        with pytest.raises(PromptImageError, match="the limit is 5 MB"):
            extract_prompt_images([_image_block(data=big)])

    def test_rejects_too_many_images(self) -> None:
        with pytest.raises(PromptImageError, match=f"at most {MAX_PROMPT_IMAGES}"):
            extract_prompt_images([_image_block()] * (MAX_PROMPT_IMAGES + 1))


class TestProviderSerialization:
    def test_anthropic_sends_base64_image_blocks_before_text(self) -> None:
        msg = Message(role=Role.USER, content="What broke?", images=[IMAGE])
        _, api_messages = AnthropicProvider._messages_to_anthropic([msg])
        assert api_messages[0]["content"] == [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": PNG_B64},
            },
            {"type": "text", "text": "What broke?"},
        ]

    def test_anthropic_cache_breakpoint_marks_last_image_message_block(self) -> None:
        msg = Message(role=Role.USER, content="What broke?", images=[IMAGE])
        _, api_messages = AnthropicProvider._messages_to_anthropic([msg])
        AnthropicProvider._apply_message_cache_breakpoint(api_messages, 1)
        assert api_messages[0]["content"][-1]["cache_control"] == {"type": "ephemeral"}

    def test_text_only_user_messages_are_unchanged(self) -> None:
        msg = Message(role=Role.USER, content="plain")
        _, api_messages = AnthropicProvider._messages_to_anthropic([msg])
        assert api_messages[0]["content"] == "plain"
        assert OpenAIProvider._messages_to_openai([msg])[0]["content"] == "plain"

    def test_openai_chat_uses_image_url_parts(self) -> None:
        msg = Message(role=Role.USER, content="Match this", images=[IMAGE])
        content = OpenAIProvider._messages_to_openai([msg])[0]["content"]
        assert content == [
            {"type": "text", "text": "Match this"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG_B64}"}},
        ]

    def test_openai_responses_uses_input_image_parts(self) -> None:
        msg = Message(role=Role.USER, content="Match this", images=[IMAGE])
        _, items = OpenAIProvider._messages_to_responses_input([msg])
        assert items[0]["content"] == [
            {"type": "input_text", "text": "Match this"},
            {"type": "input_image", "image_url": f"data:image/png;base64,{PNG_B64}"},
        ]

    def test_gemini_uses_inline_data_parts(self) -> None:
        provider = GeminiProvider(api_key="test-key")
        msg = Message(role=Role.USER, content="Match this", images=[IMAGE])
        contents = provider._messages_to_contents([msg])
        assert contents[0]["parts"] == [
            {"inlineData": {"mimeType": "image/png", "data": PNG_B64}},
            {"text": "Match this"},
        ]


class TestVisionCapability:
    @pytest.mark.parametrize(
        ("provider", "model", "base_url", "expected"),
        [
            ("anthropic", "claude-sonnet-5-5", None, True),
            ("gemini", "gemini-4-hydrogen", None, True),
            ("openai", "gpt-6", None, True),
            ("openrouter", "anthropic/claude-sonnet-5-5", None, True),
            ("openai-compatible", "llama", "http://localhost:11434/v1", False),
        ],
    )
    def test_declared_vision_support(
        self, provider: str, model: str, base_url: str | None, expected: bool
    ) -> None:
        assert resolve_capabilities(provider, model, base_url=base_url).vision is expected

    def test_override_enables_vision_for_local_endpoint(self) -> None:
        caps = resolve_capabilities(
            "openai-compatible",
            "llava",
            base_url="http://localhost:11434/v1",
            overrides={"vision": True},
        )
        assert caps.vision is True

    def test_vision_does_not_change_routing_flag_count(self) -> None:
        assert "vision" not in ProviderCapabilities(vision=True).enabled_flags()


class _StubProvider(LLMProvider):
    def __init__(self, *, vision: bool) -> None:
        self._vision = vision
        self.closed = False

    def capabilities(self, model: str | None = None) -> ProviderCapabilities:
        del model
        return ProviderCapabilities(vision=self._vision)

    async def close(self) -> None:
        self.closed = True

    async def complete(self, messages, tools=None, config=None):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def stream(self, messages, tools=None, config=None):  # type: ignore[no-untyped-def]
        raise NotImplementedError
        yield


class TestRunnerImageSupport:
    @pytest.mark.asyncio
    async def test_rejects_images_for_model_without_vision(self) -> None:
        llm = _StubProvider(vision=False)
        cfg = AgentConfig(provider="openai-compatible", model="llama")
        with pytest.raises(ImageInputUnsupportedError, match="does not accept images"):
            await _ensure_image_support(llm, cfg, [IMAGE])
        assert llm.closed is True

    @pytest.mark.asyncio
    async def test_accepts_images_for_vision_model_and_text_for_any(self) -> None:
        await _ensure_image_support(_StubProvider(vision=True), AgentConfig(), [IMAGE])
        await _ensure_image_support(_StubProvider(vision=False), AgentConfig(), None)


class TestHistoryCarriesImages:
    def test_message_round_trips_through_persistence(self) -> None:
        msg = Message(role=Role.USER, content="look", images=[IMAGE])
        restored = deserialize_message(json.loads(json.dumps(serialize_message(msg))))
        assert restored.images == [IMAGE]

    def test_follow_up_turn_attaches_images_to_new_user_message(self, tmp_path: Path) -> None:
        session = DevSession(repo_path=str(tmp_path))
        session.messages = [
            Message(role=Role.SYSTEM, content="sys"),
            Message(role=Role.USER, content="first"),
            Message(role=Role.ASSISTANT, content="ok"),
        ]
        run = session.prepare_next_run("second", config=AgentConfig(), images=[IMAGE])
        assert run.messages[-1] == Message(role=Role.USER, content="second", images=[IMAGE])

    def test_token_estimate_counts_images(self) -> None:
        plain = Message(role=Role.USER, content="look")
        with_image = Message(role=Role.USER, content="look", images=[IMAGE])
        assert estimate_messages_tokens([with_image]) > estimate_messages_tokens([plain]) + 1000


class _QueueReader:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def feed(self, obj: dict[str, Any]) -> None:
        await self._queue.put((json.dumps(obj) + "\n").encode("utf-8"))

    async def close(self) -> None:
        await self._queue.put(b"")

    async def readline(self) -> bytes:
        return await self._queue.get()


class _QueueWriter:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._buffer = bytearray()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            if line.strip():
                self.messages.put_nowait(json.loads(line))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


class TestACPPromptWithImages:
    async def _run_prompt(
        self, tmp_path: Path, prompt: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], list[tuple[str, list[ImageContent]]]]:
        reader = _QueueReader()
        writer = _QueueWriter()
        seen: list[tuple[str, list[ImageContent]]] = []

        async def _executor(
            session: ACPSession,
            prompt_text: str,
            cfg: ForgeConfig,
            agent_cfg: AgentConfig,
            bus: EventBus,
            gate: ApprovalGate,
            token: CancellationToken,
        ) -> AgentRun:
            del cfg, agent_cfg, bus, gate, token
            seen.append((prompt_text, list(session.turn_images)))
            return AgentRun(
                task=prompt_text,
                repo_path=session.cwd,
                config=AgentConfig(),
                state=RunState.COMPLETED,
                messages=[Message(role=Role.ASSISTANT, content="Seen.")],
            )

        server = ACPServer(approval_mode="auto", run_executor=_executor)
        srv_task = asyncio.create_task(server.serve(reader, writer))
        try:
            await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            await writer.messages.get()
            await reader.feed(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "session/new",
                    "params": {"cwd": str(tmp_path)},
                }
            )
            session_id = (await writer.messages.get())["result"]["sessionId"]
            await reader.feed(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/prompt",
                    "params": {"sessionId": session_id, "prompt": prompt},
                }
            )
            while True:
                msg = await asyncio.wait_for(writer.messages.get(), timeout=3.0)
                if msg.get("id") == 3:
                    return msg, seen
        finally:
            await reader.close()
            await asyncio.wait_for(srv_task, timeout=3.0)

    @pytest.mark.asyncio
    async def test_images_reach_the_run_executor(self, tmp_path: Path) -> None:
        resp, seen = await self._run_prompt(
            tmp_path, [_image_block(), {"type": "text", "text": "Fix this layout"}]
        )
        assert resp["result"]["stopReason"] == "end_turn"
        assert seen == [("Fix this layout", [IMAGE])]

    @pytest.mark.asyncio
    async def test_image_only_prompt_gets_placeholder_text(self, tmp_path: Path) -> None:
        resp, seen = await self._run_prompt(tmp_path, [_image_block()])
        assert "result" in resp
        assert seen == [(IMAGE_ONLY_PROMPT_TEXT, [IMAGE])]

    @pytest.mark.asyncio
    async def test_invalid_image_returns_invalid_params(self, tmp_path: Path) -> None:
        resp, seen = await self._run_prompt(tmp_path, [_image_block(mime="image/bmp")])
        assert resp["error"]["code"] == -32602
        assert "Unsupported image type" in resp["error"]["message"]
        assert seen == []
