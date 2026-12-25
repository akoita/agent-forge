#!/usr/bin/env python3
"""A scripted model server for the CI jobs that follow the README and the user guide.

    python3 scripts/quickstart_stub_model.py [--port 8790]

It answers ``POST /v1/chat/completions`` without any API key. The first call
asks for one ``edit_file`` that fixes ``examples/buggy-app``'s ``health()``;
every later call ends the turn. The job then runs the README's
``agent-forge run`` command against it with ``--provider openai-compatible``,
so the sandbox, patch export and verifier run for real while no model is paid.

It also answers as Google's Gemini API, for the timed first fix in Studio
(``apps/desktop/e2e/first-fix.spec.ts``). There it accepts the key
``scripted-key``, makes the same edit, and then runs the project's tests.
Standard library only, and it listens on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

FIX = {
    "path": "app.py",
    "old_text": 'return {"status": "error"}, 500',
    "new_text": 'return {"status": "ok"}, 200',
}

GEMINI_KEY = "scripted-key"
TEST_COMMAND = "python3 -m unittest"


def _reply(request: dict[str, Any]) -> dict[str, Any]:
    messages = request.get("messages", [])
    already_edited = any(m.get("role") == "tool" for m in messages)
    if already_edited:
        message: dict[str, Any] = {
            "role": "assistant",
            "content": "health() now returns 200 with status ok.",
        }
        finish = "stop"
    else:
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_fix_health",
                    "type": "function",
                    "function": {"name": "edit_file", "arguments": json.dumps(FIX)},
                }
            ],
        }
        finish = "tool_calls"
    return {
        "id": f"stub-{time.time_ns()}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": request.get("model", "stub"),
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
    }


def _sse(body: dict[str, Any]) -> bytes:
    """Return *body* as a one-chunk Chat Completions stream."""
    choice = body["choices"][0]
    delta = dict(choice["message"])
    if delta.get("tool_calls"):
        delta["tool_calls"] = [{"index": 0, **call} for call in delta["tool_calls"]]
    chunk = {**body, "object": "chat.completion.chunk"}
    chunk["choices"] = [{"index": 0, "delta": delta, "finish_reason": choice["finish_reason"]}]
    usage = {**body, "object": "chat.completion.chunk", "choices": []}
    lines = [f"data: {json.dumps(chunk)}", f"data: {json.dumps(usage)}", "data: [DONE]"]
    return ("\n\n".join(lines) + "\n\n").encode()


def _gemini_reply(request: dict[str, Any]) -> dict[str, Any]:
    """Edit the file, run the tests, then say how they went."""
    results = [
        part["functionResponse"]
        for content in request.get("contents", [])
        for part in content.get("parts", [])
        if "functionResponse" in part
    ]
    part: dict[str, Any]
    if not request.get("tools"):  # The model check and the session's name.
        part = {"text": "Fix the health check"}
    elif not results:
        part = {"functionCall": {"name": "edit_file", "args": FIX}}
    elif len(results) == 1:
        part = {"functionCall": {"name": "run_shell", "args": {"command": TEST_COMMAND}}}
    elif "error" in results[-1].get("response", {}):
        part = {"text": "I changed health(), but the tests did not pass."}
    else:
        part = {"text": "health() now returns 200 with status ok, and the tests pass."}
    return {
        "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 10,
            "totalTokenCount": 20,
        },
    }


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if urlsplit(self.path).path != "/v1beta/models":
            self.send_error(404)
        elif self.headers.get("x-goog-api-key") != GEMINI_KEY:
            self.send_error(401)
        else:
            self._send(b'{"models": []}', "application/json")

    def _answer_gemini(self, path: str) -> None:
        if parse_qs(urlsplit(self.path).query).get("key") != [GEMINI_KEY]:
            self.send_error(401)
            return
        payload = json.dumps(_gemini_reply(self._read_json())).encode()
        if path.endswith(":streamGenerateContent"):
            self._send(b"data: " + payload + b"\n\n", "text/event-stream")
        else:
            self._send(payload, "application/json")

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        request: dict[str, Any] = json.loads(self.rfile.read(length) or b"{}")
        return request

    def _send(self, payload: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path.startswith("/v1beta/models/"):
            self._answer_gemini(path)
            return
        if not self.path.endswith("/chat/completions"):
            self.send_error(404)
            return
        request = self._read_json()
        body = _reply(request)
        if request.get("stream"):
            self._send(_sse(body), "text/event-stream")
        else:
            self._send(json.dumps(body).encode(), "application/json")

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"stub model: {fmt % args}", flush=True)


def main() -> None:
    """Serve until interrupted."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _Handler)
    print(f"stub model listening on http://127.0.0.1:{args.port}/v1", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
