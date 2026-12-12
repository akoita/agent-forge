"""Hold a conversation with an agent that keeps working in the same folder.

Run it:
    python examples/apps/chat_session.py              # a real model
    python examples/apps/chat_session.py --scripted   # no key, for tests

What it shows: `Agent.session()` turns that see the earlier turns, in a scratch
folder seeded with a file. Guide: docs/features/agentic-apps.md
"""

from __future__ import annotations

import argparse
from pathlib import Path

from agent_forge import Agent

NOTES = "- Book flights to Lisbon\n- Renew passport\n"


def scripted_options() -> dict:
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    model = ScriptedModel(
        [
            call("read_file", path="todo.md"),
            reply("You have 2 items: book flights to Lisbon, and renew your passport."),
            call("edit_file", path="todo.md", old_text="- Renew passport\n", new_text=""),
            reply("Done: I removed 'Renew passport'. One item is left: book flights to Lisbon."),
        ]
    )
    return {
        "provider_factory": model.factory,
        "sandbox_factory": FolderSandbox.factory,
        "api_key": "unused",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scripted", action="store_true", help="use a scripted model, no key")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    args = parser.parse_args()

    agent = Agent(
        provider=args.provider,
        model=args.model,
        max_cost_usd=0.10,
        instructions="You keep the user's todo list in todo.md. Answer briefly.",
        **(scripted_options() if args.scripted else {}),
    )
    with agent.session(files={"todo.md": NOTES}, persist=False) as chat:
        for prompt in ("What is on my list?", "I renewed my passport. Update the list."):
            print(f"you:   {prompt}")
            print(f"agent: {chat.send_sync(prompt).message}")
        print(f"todo.md now:\n{(Path(chat.workspace) / 'todo.md').read_text(encoding='utf-8')}")
        print(f"turns: {len(chat.turns)}, cost: ${chat.total_cost_usd:.4f}")


if __name__ == "__main__":
    main()
