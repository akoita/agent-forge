"""App previews never receive Studio's cookies (ADR-056)."""

from __future__ import annotations

import asyncio

import pytest

from agent_forge.acp.preview_http import (
    UnrelayableRequestError,
    pump_requests,
    strip_studio_cookies,
)
from agent_forge.sandbox.ports import PortStream


class _Sink(PortStream):
    def __init__(self) -> None:
        self.data = b""
        self.ended = False

    async def read(self) -> bytes:
        return b""

    async def write(self, data: bytes) -> None:
        self.data += data

    async def close_write(self) -> None:
        self.ended = True

    async def close(self) -> None:
        self.ended = True


async def _relay(raw: bytes) -> _Sink:
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    sink = _Sink()
    await pump_requests(reader, sink)
    assert sink.ended
    return sink


def test_only_studio_cookies_are_dropped() -> None:
    head = (
        b"GET / HTTP/1.1\r\nHost: x\r\n"
        b"cookie: af_acp_session_8765=s; theme=a=b; af_acp_browser_8765=b; my_af_acp_=1\r\n\r\n"
    )
    assert strip_studio_cookies(head) == (
        b"GET / HTTP/1.1\r\nHost: x\r\ncookie: theme=a=b; my_af_acp_=1\r\n\r\n"
    )
    only = b"GET / HTTP/1.1\r\nCookie: __Host-af_acp_session=s\r\nHost: x\r\n\r\n"
    assert strip_studio_cookies(only) == b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"


@pytest.mark.asyncio
async def test_every_request_on_a_connection_is_cleaned_and_bodies_pass_through() -> None:
    body = b"Cookie: af_acp_session=in-a-body\r\n\r\n"
    chunked = b"5;x=1\r\nhello\r\n0\r\nTrailer: 1\r\n\r\n"
    cookie = b"Cookie: af_acp_session=SECRET\r\n"
    raw = (
        b"POST /a HTTP/1.1\r\n" + cookie + b"Content-Length: %d\r\n\r\n" % len(body) + body
        + b"POST /b HTTP/1.1\r\nTransfer-Encoding: chunked\r\n" + cookie + b"\r\n" + chunked
        + b"GET /c HTTP/1.1\r\n" + cookie + b"\r\n"
    )  # fmt: skip
    sink = await _relay(raw)
    assert sink.data == raw.replace(cookie, b"")


@pytest.mark.asyncio
async def test_websocket_frames_pass_through_after_the_upgrade() -> None:
    frames = bytes(range(256)) * 4
    raw = b"GET /ws HTTP/1.1\r\nUpgrade: websocket\r\nCookie: af_acp_session=S\r\n\r\n" + frames
    sink = await _relay(raw)
    assert sink.data == b"GET /ws HTTP/1.1\r\nUpgrade: websocket\r\n\r\n" + frames


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n",
        b"POST / HTTP/1.1\r\nContent-Length: nope\r\n\r\n",
        b"POST / HTTP/1.1\r\nContent-Length: 10\r\n\r\nabc",
        b"POST / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n",
        b"GET / HTTP/1.1\r\nX: " + b"a" * 70_000 + b"\r\n\r\n",
    ],
)
async def test_a_request_it_cannot_frame_ends_the_connection(raw: bytes) -> None:
    with pytest.raises(UnrelayableRequestError):
        await _relay(raw)
