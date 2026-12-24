"""Relay a browser's requests to a previewed app without Studio's cookies.

Browsers send a cookie to every port of its host, so a previewed app on
``127.0.0.1`` would receive Studio's session. This drops those cookies from
each request on the connection and passes everything else through unchanged.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

from agent_forge.sandbox.ports import pump

if TYPE_CHECKING:
    from agent_forge.sandbox.ports import PortStream

MAX_HEAD_BYTES = 256 * 1024
"""Longest request head (and chunk-size line) the relay accepts."""

STUDIO_COOKIE_PREFIXES = (b"af_acp_", b"__Host-af_acp_")

_REQUEST_LINE = re.compile(rb"^[!-~]+ [^\r\n]+ HTTP/1\.[01]\r\n")


class UnrelayableRequestError(ConnectionError):
    """The relay cannot tell where a request ends, so it cannot vouch for its cookies."""


def strip_studio_cookies(head: bytes) -> bytes:
    """Return a request head without the cookies Studio sets."""
    lines = head.split(b"\r\n")
    kept: list[bytes] = []
    for line in lines:
        name, colon, value = line.partition(b":")
        if colon and name.strip().lower() == b"cookie":
            pairs = [
                pair.strip()
                for pair in value.split(b";")
                if pair.strip() and not pair.strip().startswith(STUDIO_COOKIE_PREFIXES)
            ]
            if not pairs:
                continue
            line = name + b": " + b"; ".join(pairs)
        kept.append(line)
    return b"\r\n".join(kept)


def _header(head: bytes, name: bytes) -> bytes:
    for line in head.split(b"\r\n")[1:]:
        key, _, value = line.partition(b":")
        if key.strip().lower() == name:
            return value.strip().lower()
    return b""


async def _copy_exactly(reader: asyncio.StreamReader, sink: PortStream, count: int) -> None:
    while count > 0:
        data = await reader.read(min(count, 65536))
        if not data:
            raise UnrelayableRequestError("the browser closed the connection mid-request")
        await sink.write(data)
        count -= len(data)


async def _copy_chunked(reader: asyncio.StreamReader, sink: PortStream) -> None:
    while True:
        line = await reader.readuntil(b"\r\n")
        await sink.write(line)
        size = int(line.split(b";", 1)[0].strip(), 16)
        if size == 0:
            break
        await _copy_exactly(reader, sink, size + 2)
    while line != b"\r\n":  # trailers, then the blank line that ends the body
        line = await reader.readuntil(b"\r\n")
        await sink.write(line)


async def pump_requests(reader: asyncio.StreamReader, sink: PortStream) -> None:
    """Copy HTTP/1 requests from the browser to the app, minus Studio's cookies.

    Raises:
        UnrelayableRequestError: The bytes are not HTTP/1 requests this relay can frame.
    """
    while True:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            break  # the browser is done; a partial head is of no use to the app
        except asyncio.LimitOverrunError as exc:
            raise UnrelayableRequestError("the request head is too long") from exc
        if not _REQUEST_LINE.match(head):
            raise UnrelayableRequestError("the preview relays HTTP/1 requests only")
        await sink.write(strip_studio_cookies(head))
        if _header(head, b"upgrade"):
            await pump(reader, sink)  # a WebSocket: no more request heads follow
            return
        try:
            if b"chunked" in _header(head, b"transfer-encoding"):
                await _copy_chunked(reader, sink)
            else:
                await _copy_exactly(reader, sink, int(_header(head, b"content-length") or 0))
        except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            raise UnrelayableRequestError("the request body could not be read") from exc
    await sink.close_write()
