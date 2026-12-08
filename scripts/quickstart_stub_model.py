#!/usr/bin/env python3
"""A scripted OpenAI-compatible model server for the README quick-start CI job.

    python3 scripts/quickstart_stub_model.py [--port 8790]

It answers ``POST /v1/chat/completions`` without any API key. The first call
asks for one ``edit_file`` that fixes ``examples/buggy-app``'s ``health()``;
every later call ends the turn. The job then runs the README's
``agent-forge run`` command against it with ``--provider openai-compatible``,
so the sandbox, patch export and verifier run for real while no model is paid.
Standard library only, and it listens on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FIX = {
    "path": "app.py",
    "old_text": 'return {"status": "error"}, 500',
    "new_text": 'return {"status": "ok"}, 200',
}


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


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if not self.path.endswith("/chat/completions"):
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        body = _reply(request)
        if request.get("stream"):
            payload = _sse(body)
            content_type = "text/event-stream"
        else:
            payload = json.dumps(body).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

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
