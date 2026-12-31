"""Multi-turn conversations in the public API (#574).

``Agent.session()`` returns a :class:`Session`. Each :meth:`Session.send` is a
turn that sees the earlier ones, built on the same ``DevSession`` state that
``agent-forge chat`` and Studio use (ADR-050)::

    with agent.session(repo=".") as chat:
        chat.send_sync("What does this project do?")
        reply = chat.send_sync("Add a --verbose flag to its CLI.")
        print(reply.message)
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_forge.agent.session import DevSession, SessionStore
    from agent_forge.sdk import Agent, RunResult

__all__ = ["Session", "Turn"]


@dataclass(frozen=True)
class Turn:
    """One finished turn of a session."""

    prompt: str
    reply: str
    state: str
    run_id: str
    total_tokens: int
    cost_usd: float


class Session:
    """A conversation with an :class:`~agent_forge.Agent` over several turns.

    Create one with :meth:`agent_forge.Agent.session`. Use it as a context
    manager, or call :meth:`close`, to remove a scratch folder.
    """

    def __init__(
        self,
        agent: Agent,
        dev_session: DevSession,
        *,
        store: SessionStore | None,
        scratch: bool,
    ) -> None:
        """Wrap *dev_session*; use :meth:`agent_forge.Agent.session` instead."""
        self._agent = agent
        self._dev = dev_session
        self._store = store
        self._scratch = scratch
        self._closed = False
        self._lock = asyncio.Lock()

    @classmethod
    def open(
        cls,
        agent: Agent,
        *,
        repo: str | Path | None,
        files: Mapping[str, str | bytes] | None,
        resume: str | None,
        sessions_dir: str | Path | None,
        persist: bool,
    ) -> Session:
        """Create or resume a session for *agent*."""
        from agent_forge.agent.session import DevSession, SessionStore
        from agent_forge.sdk import _make_scratch

        store = SessionStore(Path(sessions_dir).expanduser() if sessions_dir else None)
        if resume is not None:
            if repo is not None or files:
                msg = "a resumed session uses its own folder; leave out repo and files"
                raise ValueError(msg)
            return cls(agent, store.load(resume), store=store if persist else None, scratch=False)
        if files and repo is not None:
            msg = "files seed a scratch folder; pass them without repo"
            raise ValueError(msg)
        scratch = repo is None
        folder = _make_scratch(files or {}) if scratch else Path(repo).expanduser().resolve()  # type: ignore[arg-type]
        cfg = agent.config
        dev = DevSession(
            repo_path=str(folder),
            provider=agent.provider,
            model=agent.model,
            profile_id=agent.profile.id if agent.profile is not None else None,
            approval_mode=cfg.agent.approval_mode,
            sandbox_backend=cfg.sandbox.backend,
            sandbox_image=cfg.sandbox.image,
        )
        return cls(agent, dev, store=store if persist else None, scratch=scratch)

    @property
    def id(self) -> str:
        """The session id, for :meth:`agent_forge.Agent.session` ``resume=``."""
        return self._dev.id

    @property
    def workspace(self) -> str:
        """The folder the session works on."""
        return self._dev.repo_path

    @property
    def turns(self) -> list[Turn]:
        """Finished turns, oldest first."""
        return [
            Turn(
                prompt=t.prompt,
                reply=t.response,
                state=t.state,
                run_id=t.run_id,
                total_tokens=t.tokens.total_tokens,
                cost_usd=t.cost_usd,
            )
            for t in self._dev.turns
        ]

    @property
    def total_cost_usd(self) -> float:
        """Estimated cost of every turn so far."""
        return self._dev.total_cost_usd

    async def send(self, prompt: str, *, output_type: Any = None) -> RunResult:
        """Run one turn and return its result.

        Args:
            prompt: The next message.
            output_type: As in :meth:`agent_forge.Agent.run`: a type the turn's
                result must have, returned in ``RunResult.output``.

        Raises:
            RuntimeError: The session is closed.
        """
        if self._closed:
            msg = "this session is closed"
            raise RuntimeError(msg)
        async with self._lock:
            with self._keeping_steps(prompt):
                result = await self._agent._run_in(
                    prompt,
                    self._dev.repo_path,
                    verify_command=None,
                    base_revision=None,
                    event_bus=None,
                    outputs=None,
                    output_type=output_type,
                    scratch=self._scratch,
                    dev_session=self._dev,
                )
            if self._store is not None:
                await asyncio.to_thread(self._store.save, self._dev)
            return result

    def _keeping_steps(self, prompt: str) -> contextlib.AbstractContextManager[None]:
        """Keep the turn's finished steps, should this program be killed before it ends.

        A saved session names the turn's run before it starts, so ``resume=``
        records the cut turn from the run's journal (ADR-071). A session that
        is not saved cannot be resumed, so it has nothing to keep.
        """
        store = self._store
        if store is None:
            return contextlib.nullcontext()
        from agent_forge.agent.cut_turn import turn_in_flight

        dev = self._dev
        return turn_in_flight(dev, prompt, lambda: store.save(dev))

    def send_sync(self, prompt: str, *, output_type: Any = None) -> RunResult:
        """Blocking form of :meth:`send`, for scripts without an event loop."""
        return asyncio.run(self.send(prompt, output_type=output_type))

    def close(self) -> None:
        """End the session, removing its scratch folder if it has one."""
        self._closed = True
        if self._scratch:
            shutil.rmtree(self._dev.repo_path, ignore_errors=True)

    def __enter__(self) -> Session:
        """Use as ``with agent.session() as chat:``."""
        return self

    def __exit__(self, *_exc_info: object) -> None:
        """Close the session."""
        self.close()

    async def __aenter__(self) -> Session:
        """Use as ``async with agent.session() as chat:``."""
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Close the session."""
        self.close()
