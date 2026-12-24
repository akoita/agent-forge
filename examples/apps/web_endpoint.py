"""Serve an agent over HTTP: a typed endpoint and a live event stream.

Run it (needs `pip install -e ".[service]"` for FastAPI and uvicorn):
    python examples/apps/web_endpoint.py               # serve on 127.0.0.1:8088 with a real model
    python examples/apps/web_endpoint.py --scripted    # no key: call both endpoints once and exit

    curl -s localhost:8088/triage -H 'content-type: application/json' \\
      -d '{"message": "The app crashes when I upload a photo"}'
    curl -N localhost:8088/triage/stream -H 'content-type: application/json' \\
      -d '{"message": "Login button does nothing"}'

What it shows: `output_type` behind a JSON endpoint, and `Agent.stream` as
server-sent events. Guide: docs/features/agentic-apps.md
"""

from __future__ import annotations

import argparse
import json
import os
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from agent_forge import Agent

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


class TriageRequest(BaseModel):
    message: str


class Ticket(BaseModel):
    title: str
    area: Literal["upload", "auth", "billing", "other"]
    severity: Literal["low", "medium", "high"]


def create_app(make_agent: Callable[[], Agent]):
    """Build the FastAPI app. *make_agent* returns the agent for one request."""
    from fastapi import FastAPI
    from fastapi.responses import StreamingResponse

    app = FastAPI(title="Triage agent")
    task = "Turn this user report into a ticket:\n\n{message}"

    @app.post("/triage")
    async def triage(body: TriageRequest) -> Ticket:
        result = await make_agent().run(task.format(message=body.message), output_type=Ticket)
        if result.output is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=502, detail=result.error or result.state)
        return result.output

    @app.post("/triage/stream")
    async def triage_stream(body: TriageRequest) -> StreamingResponse:
        async def events() -> AsyncIterator[str]:
            stream = make_agent().stream(task.format(message=body.message), output_type=Ticket)
            async for event in stream:
                payload = event.to_dict()
                if event.kind == "run_finished" and event.result and event.result.output:
                    payload["ticket"] = event.result.output.model_dump()
                yield f"event: {event.kind}\ndata: {json.dumps(payload)}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return app


def scripted_agent() -> Agent:
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    model = ScriptedModel(
        [
            call("submit_result", title="Crash on photo upload", area="upload", severity="high"),
            reply("Filed."),
        ]
    )
    return Agent(
        provider_factory=model.factory, sandbox_factory=FolderSandbox.factory, api_key="unused"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scripted", action="store_true", help="call the endpoints once, no key")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8088")))
    args = parser.parse_args()

    try:
        import fastapi  # noqa: F401
        import uvicorn
    except ImportError:
        raise SystemExit(
            'This example needs FastAPI and uvicorn: pip install -e ".[service]"'
        ) from None

    if args.scripted:
        from fastapi.testclient import TestClient

        client = TestClient(create_app(scripted_agent))
        body = {"message": "The app crashes when I upload a photo"}
        print("POST /triage ->", client.post("/triage", json=body).json())
        stream = client.post("/triage/stream", json=body).text
        kinds = [
            line.removeprefix("event: ")
            for line in stream.splitlines()
            if line.startswith("event: ")
        ]
        print("POST /triage/stream ->", " ".join(kinds))
        return

    import uvicorn

    def make_agent() -> Agent:
        return Agent(provider=args.provider, model=args.model, max_cost_usd=0.05)

    uvicorn.run(create_app(make_agent), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
