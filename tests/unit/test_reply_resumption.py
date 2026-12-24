"""Claude replies that stop early are continued, within the step and run limits."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import LLMConfig, LLMResponse, Message, Role, TokenUsage
from agent_forge.llm.errors import LLMResponseError
from agent_forge.testing import FolderSandbox
from agent_forge.token_budget import MAX_STEP_OUTPUT_TOKENS, MAX_STEP_RESUMES
from agent_forge.tools.base import ToolRegistry

if TYPE_CHECKING:
    from pathlib import Path

_URL = "https://api.anthropic.com/v1/messages"
_MODEL = "claude-haiku-5-5"
_BETA = "resumption-2026-10-08"
_THINKING = {"type": "thinking", "thinking": "", "signature": "sig-1"}


def _sse(events: list[dict[str, Any]]) -> httpx.Response:
    body = "".join(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n" for ev in events)
    return httpx.Response(200, text=body)


def _start(prompt_tokens: int) -> dict[str, Any]:
    return {"type": "message_start", "message": {"usage": {"input_tokens": prompt_tokens}}}


def _block(
    index: int,
    block: dict[str, Any],
    *deltas: tuple[dict[str, Any], bool],
    incomplete: bool = False,
) -> list[dict[str, Any]]:
    stop: dict[str, Any] = {"type": "content_block_stop", "index": index}
    if incomplete:
        stop["incomplete"] = True
    return [
        {"type": "content_block_start", "index": index, "content_block": block},
        *(
            {"type": "content_block_delta", "index": index, "replayed": replayed, "delta": delta}
            for delta, replayed in deltas
        ),
        stop,
    ]


def _text(text: str, *, replayed: bool = False) -> tuple[dict[str, Any], bool]:
    return {"type": "text_delta", "text": text}, replayed


def _json(part: str, *, replayed: bool = False) -> tuple[dict[str, Any], bool]:
    return {"type": "input_json_delta", "partial_json": part}, replayed


def _end(reason: str, output_tokens: int, token: str | None = None) -> list[dict[str, Any]]:
    delta: dict[str, Any] = {"stop_reason": reason}
    if reason in ("max_tokens", "server_timeout"):
        resumption = {"type": "available", "token": token} if token else {"type": "unavailable"}
        delta["stop_details"] = {"type": reason, "resumption": resumption}
    return [
        {"type": "message_delta", "delta": delta, "usage": {"output_tokens": output_tokens}},
        {"type": "message_stop"},
    ]


def _paused_text(*, resumable: bool = True, reason: str = "max_tokens") -> httpx.Response:
    return _sse(
        [
            _start(100),
            *_block(0, dict(_THINKING)),
            *_block(1, {"type": "text", "text": ""}, _text("An ind"), incomplete=True),
            *_end(reason, 50, "tok-1" if resumable else None),
        ]
    )


def _finished_text() -> httpx.Response:
    return _sse(
        [
            _start(150),
            *_block(
                0,
                {"type": "text", "text": ""},
                _text("An ind", replayed=True),
                _text("ex speeds up reads."),
            ),
            *_end("end_turn", 20),
        ]
    )


async def _stream(config: LLMConfig, **provider: Any) -> tuple[str, LLMResponse]:
    chunks = [
        chunk
        async for chunk in AnthropicProvider(api_key="k", **provider).stream(
            [Message(role=Role.USER, content="Explain indexes")], config=config
        )
    ]
    return "".join(c.content or "" for c in chunks), chunks[-1]


def _config(**kwargs: Any) -> LLMConfig:
    return LLMConfig(**{"model": _MODEL, "allow_resume": lambda _usage: True, **kwargs})


def _bodies(route: respx.Route) -> list[dict[str, Any]]:
    return [json.loads(call.request.content) for call in route.calls]


class TestAnthropicResumption:
    @respx.mock
    @pytest.mark.asyncio
    @pytest.mark.parametrize("reason", ["max_tokens", "server_timeout"])
    async def test_cut_off_reply_continues_where_it_stopped(self, reason: str) -> None:
        route = respx.post(_URL).mock(side_effect=[_paused_text(reason=reason), _finished_text()])

        text, final = await _stream(_config())

        # The repeated start of the unfinished block is not shown twice.
        assert text == "An index speeds up reads."
        assert final.finish_reason == "stop"
        assert final.reasoning_blocks == [_THINKING]
        assert final.usage.prompt_tokens == 250
        assert final.usage.completion_tokens == 70
        assert final.context_tokens == 150

        first, second = _bodies(route)
        assert first["resumption"] == {"type": "enabled"}
        assert second["resumption"] == {"type": "enabled", "token": "tok-1"}
        assert second["messages"] == [
            *first["messages"],
            {"role": "assistant", "content": [_THINKING]},
        ]
        changed = {"messages", "resumption"}
        assert {k: v for k, v in second.items() if k not in changed} == {
            k: v for k, v in first.items() if k not in changed
        }
        assert all(_BETA in call.request.headers["anthropic-beta"] for call in route.calls)

    @respx.mock
    @pytest.mark.asyncio
    async def test_complete_blocks_add_up_over_several_pauses(self) -> None:
        call_a = {"type": "tool_use", "id": "a", "name": "read_file", "input": {}}
        call_b = {"type": "tool_use", "id": "b", "name": "write_file", "input": {}}
        route = respx.post(_URL).mock(
            side_effect=[
                _sse(
                    [
                        _start(10),
                        *_block(0, call_a, _json('{"path": "a"}')),
                        *_block(1, call_b, _json('{"path"'), incomplete=True),
                        *_end("max_tokens", 5, "tok-1"),
                    ]
                ),
                _sse(
                    [
                        _start(15),
                        *_block(
                            0,
                            call_b,
                            _json('{"path"', replayed=True),
                            _json(': "b'),
                            incomplete=True,
                        ),
                        *_end("max_tokens", 5, "tok-2"),
                    ]
                ),
                _sse(
                    [
                        _start(20),
                        *_block(0, call_b, _json('{"path": "b', replayed=True), _json('"}')),
                        *_end("tool_use", 5),
                    ]
                ),
            ]
        )

        _text_out, final = await _stream(_config())

        assert final.finish_reason == "tool_calls"
        assert [(c.id, c.arguments) for c in final.tool_calls] == [
            ("a", {"path": "a"}),
            ("b", {"path": "b"}),
        ]
        third = _bodies(route)[2]
        assert third["resumption"] == {"type": "enabled", "token": "tok-2"}
        assert third["messages"][1:] == [
            {"role": "assistant", "content": [{**call_a, "input": {"path": "a"}}]}
        ]

    @respx.mock
    @pytest.mark.asyncio
    async def test_reply_is_kept_when_the_caller_or_the_api_says_no(self) -> None:
        asked: list[TokenUsage] = []

        def _refuse(usage: TokenUsage) -> bool:
            asked.append(usage)
            return False

        route = respx.post(_URL).mock(side_effect=[_paused_text(), _paused_text(resumable=False)])

        for _ in range(2):
            text, final = await _stream(_config(allow_resume=_refuse))
            assert (text, final.finish_reason) == ("An ind", "length")
        assert route.call_count == 2
        # A reply without a token never reaches the caller's check.
        assert [usage.completion_tokens for usage in asked] == [50]

    @respx.mock
    @pytest.mark.asyncio
    async def test_failed_resume_keeps_the_paid_reply(self) -> None:
        refused = httpx.Response(400, json={"error": {"message": "request changed"}})
        respx.post(_URL).mock(side_effect=[_paused_text(), refused])

        text, final = await _stream(_config())

        assert (text, final.finish_reason) == ("An ind", "length")
        assert final.usage.completion_tokens == 50

    @respx.mock
    @pytest.mark.asyncio
    async def test_stream_error_is_not_a_finished_reply(self) -> None:
        error = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        broken = [_start(1), *_block(0, {"type": "text", "text": ""}, _text("Half")), error]
        respx.post(_URL).mock(return_value=_sse(broken))

        with pytest.raises(LLMResponseError, match="Overloaded"):
            await _stream(_config())

    @respx.mock
    @pytest.mark.asyncio
    async def test_complete_resumes_too(self) -> None:
        respx.post(_URL).mock(side_effect=[_paused_text(), _finished_text()])

        reply = await AnthropicProvider(api_key="k").complete(
            [Message(role=Role.USER, content="Explain indexes")], config=_config()
        )

        assert reply.content == "An index speeds up reads."

    @respx.mock
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("config", "base_url"),
        [
            ({"allow_resume": None}, None),
            ({"model": "claude-sonnet-4-6"}, None),
            ({"response_schema": {"type": "object"}}, None),
            ({}, "https://gateway.example/v1"),
        ],
    )
    async def test_resumption_is_asked_for_only_where_it_works(
        self, config: dict[str, Any], base_url: str | None
    ) -> None:
        url = f"{base_url}/messages" if base_url else _URL
        route = respx.post(url).mock(return_value=_finished_text())

        await _stream(_config(**config), base_url=base_url)

        assert "resumption" not in _bodies(route)[0]
        assert _BETA not in route.calls[0].request.headers.get("anthropic-beta", "")


class _ResumingLLM(AnthropicProvider):
    """Asks to resume until refused, then ends the run on the next step."""

    def __init__(self, tokens_per_request: int) -> None:
        super().__init__(api_key="k")
        self.tokens = tokens_per_request
        self.requests: list[int] = []
        self.caps: list[int] = []

    async def complete(
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> LLMResponse:
        assert config is not None
        self.caps.append(config.max_tokens)
        if self.requests:
            return LLMResponse(content="Done.", finish_reason="stop")
        sent = 1
        while config.allow_resume is not None and config.allow_resume(self._usage(sent)):
            sent += 1
        self.requests.append(sent)
        return LLMResponse(content="Half", finish_reason="length", usage=self._usage(sent))

    def _usage(self, sent: int) -> TokenUsage:
        return TokenUsage(0, sent * self.tokens, sent * self.tokens)


async def _run(tmp_path: Path, llm: _ResumingLLM, **config: Any) -> AgentRun:
    cfg = AgentConfig(
        model=_MODEL, provider="anthropic", max_iterations=4, context_enabled=False, **config
    )
    run = AgentRun(task="Do it", repo_path=str(tmp_path), config=cfg)
    return await react_loop(run, llm, ToolRegistry(), FolderSandbox(tmp_path))


class TestStepLimits:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tokens", "requests"),
        [(MAX_STEP_OUTPUT_TOKENS // 2, 2), (100, 1 + MAX_STEP_RESUMES)],
    )
    async def test_step_stops_at_its_ceiling_and_keeps_the_reply(
        self, tmp_path: Path, tokens: int, requests: int
    ) -> None:
        llm = _ResumingLLM(tokens)

        result = await _run(tmp_path, llm)

        assert result.state == RunState.COMPLETED
        assert llm.requests == [requests]
        # Paid-for work is kept, not redone, and later steps get more room.
        assert any(m.content == "Half" for m in result.messages)
        assert llm.caps == [MAX_STEP_OUTPUT_TOKENS // 2, MAX_STEP_OUTPUT_TOKENS]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", [{"max_cost_usd": 0.0001}, {"max_tokens_per_run": 900}])
    async def test_no_extra_request_once_the_run_is_over_its_limit(
        self, tmp_path: Path, limit: dict[str, Any]
    ) -> None:
        llm = _ResumingLLM(1_000)

        result = await _run(tmp_path, llm, **limit)

        assert llm.requests == [1]
        assert result.state == RunState.TIMEOUT

    @pytest.mark.asyncio
    async def test_setting_turns_it_off(self, tmp_path: Path) -> None:
        llm = _ResumingLLM(1_000)

        result = await _run(tmp_path, llm, resume_cut_off_replies=False)

        assert llm.requests == [1]
        # The step is redone with a higher cap, as for other providers.
        assert all(m.content != "Half" for m in result.messages)
