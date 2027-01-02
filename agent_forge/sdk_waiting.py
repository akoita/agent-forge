"""Pause and resume of SDK runs that wait for an approval (ADR-081).

The rules live in :mod:`agent_forge.agent.waiting_approvals`. This module keeps
the SDK's side: the scratch folder, the result type and the agent that resumes.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.waiting_approvals import (
    WaitingApprovalError,
    WaitingGate,
    check_answer,
    load_waiting_run,
    only_runner,
)

if TYPE_CHECKING:
    from datetime import timedelta

    from agent_forge.agent.waiting_approvals import ApprovalAnswer
    from agent_forge.orchestration.events import EventBus
    from agent_forge.sdk import Agent, RunResult

#: The start of a scratch folder's name. Only such a folder is ever removed.
SCRATCH_PREFIX = "agent-forge-run-"


def check_waiting_options(
    *,
    wait_for_approval: bool,
    lifetime: timedelta | None,
    on_approval: object,
    react_loop_fn: object,
) -> None:
    """Refuse constructor arguments that cannot work with waiting approvals."""
    if not wait_for_approval:
        if lifetime is not None:
            msg = "approval_lifetime needs wait_for_approval=True"
            raise ValueError(msg)
        return
    if on_approval is not None:
        msg = "Use on_approval to ask now, or wait_for_approval to ask later, not both"
        raise ValueError(msg)
    if react_loop_fn is not None:
        msg = "wait_for_approval needs the built-in loop: a react_loop_fn cannot pause for it"
        raise ValueError(msg)
    if lifetime is not None and lifetime.total_seconds() <= 0:
        msg = "approval_lifetime must be longer than zero"
        raise ValueError(msg)


def remove_scratch(path: str | Path) -> None:
    """Remove a scratch folder, and never anything else."""
    folder = Path(path).resolve()
    in_temp = folder.parent == Path(tempfile.gettempdir()).resolve()
    if in_temp and folder.name.startswith(SCRATCH_PREFIX):
        shutil.rmtree(folder, ignore_errors=True)


async def resume_run(
    agent: Agent,
    run_id: str,
    answer: ApprovalAnswer | None,
    *,
    output_type: Any,
    event_bus: EventBus | None,
) -> RunResult:
    """Continue *run_id* with *agent*; see :meth:`agent_forge.Agent.resume`."""
    if not agent.wait_for_approval:
        msg = "Resume with an Agent created with wait_for_approval=True"
        raise ValueError(msg)
    with only_runner(run_id):
        run, record = load_waiting_run(run_id, agent.session_store.open_journal(run_id))
        if answer is not None:
            check_answer(record, answer)
        context = record.context
        if bool(context.get("output_type")) != (output_type is not None):
            msg = "Pass the same output_type as the run that paused"
            raise ValueError(msg)
        if (run.config.provider, run.config.model) != (agent.provider, agent.model):
            msg = (
                f"The run used {run.config.provider}/{run.config.model}. "
                "Resume it with the same provider and model."
            )
            raise ValueError(msg)
        if not Path(run.repo_path).is_dir():
            msg = f"The folder of run '{run_id}' is gone: {run.repo_path}"
            raise WaitingApprovalError(msg)
        gate = WaitingGate(
            run_id,
            mode=agent.config.agent.approval_mode,
            lifetime=agent.approval_lifetime,
            context=context,
            record=record,
            answer=answer,
        )
        remove = bool(context.get("remove_folder"))
        folder = run.repo_path
        result = await agent._run_in(
            run.task,
            folder,
            verify_command=None,
            base_revision=None,
            event_bus=event_bus,
            outputs=None,
            output_type=output_type,
            scratch=bool(context.get("scratch")),
            gate=gate,
            saved_run=run,
        )
        # An error before the run ends keeps the folder, so that it can resume again.
        if remove and result.state != "paused":
            remove_scratch(folder)
        return result
