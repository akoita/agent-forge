"""Default token budgets, sized from the step limit.

``max_tokens_per_run`` counts every token of every model call: the whole
prompt is sent again on each step, so a run's total grows faster than its
step count. Live runs on Claude Haiku 5.5 (December 2026, see
``docs/eval/token-budget-2026-12.md``) used 24k to 27k tokens per step on
average and up to 38k per step late in an 18-step run. A budget of 200,000
tokens stopped those runs at step 9 or 10, well before the 25-step limit.

Defaults therefore allow :data:`TOKENS_PER_STEP` tokens for each step, so the
step limit, not the token budget, ends a normal run. A prompt token read from
the provider's cache counts as one tenth of a token
(:func:`weighted_tokens`), so caching does not end a run early. The token budget stays a
guard against runaway prompts, and ``max_cost_usd`` remains the spend limit.
"""

from __future__ import annotations

from typing import Final

TOKENS_PER_STEP: Final[int] = 40_000
"""Tokens a default budget allows per step (one model reply)."""


CACHED_TOKENS_PER_BUDGET_TOKEN: Final[int] = 10
"""Cached prompt tokens that count as one token of a budget.

The supported model families charge a tenth of the input price, or less, for
a cache read, so a budget still bounds the full-price tokens a run can use.
"""


def weighted_tokens(total_tokens: int, cached_prompt_tokens: int) -> int:
    """Tokens a run has used of its budget, with cached prompt tokens at a tenth.

    Args:
        total_tokens: Every prompt and completion token, cached ones included.
        cached_prompt_tokens: The part of them read from the provider's cache.
    """
    cached = min(max(0, cached_prompt_tokens), max(0, total_tokens))
    # Round up, so a cached token is never free.
    return total_tokens - cached + -(-cached // CACHED_TOKENS_PER_BUDGET_TOKEN)


def tokens_for_steps(steps: int) -> int:
    """The default token budget for a run of at most *steps* steps."""
    return max(1, steps) * TOKENS_PER_STEP


DEFAULT_RUN_STEPS: Final[int] = 25
DEFAULT_RUN_TOKENS: Final[int] = tokens_for_steps(DEFAULT_RUN_STEPS)  # 1,000,000
DEFAULT_SUBAGENT_STEPS: Final[int] = 10
DEFAULT_SUBAGENT_TOKENS: Final[int] = tokens_for_steps(DEFAULT_SUBAGENT_STEPS)  # 400,000
DEFAULT_TICKET_STEPS: Final[int] = 12
DEFAULT_TICKET_TOKENS: Final[int] = tokens_for_steps(DEFAULT_TICKET_STEPS)  # 480,000
DEFAULT_THREAD_STEPS: Final[int] = 40
DEFAULT_THREAD_TOKENS: Final[int] = tokens_for_steps(DEFAULT_THREAD_STEPS)  # 1,600,000
DEFAULT_MAX_TICKETS: Final[int] = 12
#: Output cap for one agent model call. Thinking counts toward it; current
#: Claude, GPT and Gemini models accept at least 64K, so a step that writes a
#: whole file is not cut off. The model never sees this number.
DEFAULT_STEP_OUTPUT_TOKENS: Final[int] = 32_000
#: Ceiling the loop raises the output cap to once a reply is cut off.
MAX_STEP_OUTPUT_TOKENS: Final[int] = 64_000
#: Extra requests one step may use to continue a cut-off reply (Claude).
MAX_STEP_RESUMES: Final[int] = 3
DEFAULT_SUPER_AGENT_TOKENS: Final[int] = 6_000_000
"""Total for one Super-Agent run: room for 12 tickets at the default budget."""
