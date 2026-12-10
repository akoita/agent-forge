# Prompt and tool text A/B, December 2026

**Result:** on the 14 benchmark tasks with Claude Haiku 5.5, there were two changes. One dropped the tool list from the system prompt. The other made four tool descriptions say what each tool returns and where it stops. Together they lost nothing and used 6% fewer tokens. Agent Forge ships both.

The changes come from the Claude API prompt audit of December 2026. The eval ran on 2026-12-10 and spent $0.16.

## Setup

- **Harness:** `python -m agent_forge.eval.harness_ablation --variant default`, run once on `main` at `1a13cfc` (before) and once with the change applied (after).
- **Model:** `claude-haiku-5-5`, temperature 0. No other model family was run.
- **Tasks:** the full benchmark corpus, 14 tasks, 5 attempts each, so 70 runs per arm.
- **Limits:** 15 steps, 150,000 tokens per run. The same for both arms.
- **Verified:** the change passes the task's visible and hidden tests in a clean checkout with the network off.

What changed:

| Part | Before | After |
| --- | --- | --- |
| System prompt | `## Your Capabilities` repeated every tool's name, parameters and description | Removed; the API's tools array already carries them |
| `read_file` | "Read the contents of a file at the given path" | Says files over 100 KB are cut and how to read the rest |
| `edit_file` | "Apply a targeted edit to a file by replacing a specific text block" | Says the match is exact, only the first occurrence changes, and what a miss returns |
| `run_shell` | "Execute a shell command inside the sandboxed workspace" | Says output past 50 KB is cut, the 30 s default timeout, and to use `shell_start` for servers |
| `search_codebase` | "Search for a pattern across files in the workspace using ripgrep" | Says it returns file and line, the 20-result default, and the no-match text |

## Results

| Arm | Runs | Verified | Total tokens | Total cost | Tool error rate | Mean latency |
| --- | --- | --- | --- | --- | --- | --- |
| Before | 70 | 62 (89%) | 1,483,457 | $0.0812 | 17.6% | 8.8 s |
| After | 70 | 64 (91%) | 1,390,170 | $0.0798 | 16.9% | 8.7 s |

Raw results: [before](prompt-tool-text-2026-12/before.md) and [after](prompt-tool-text-2026-12/after.md), each with its JSON beside it.

## What it shows

- **No loss.** The only task that moved was `fix-env-template-expander`, which passed 2 of 5 before and 4 of 5 after. `fix-lru-cache-eviction` failed every attempt in both arms, as in the [harness ablation](harness-ablation-2026-12.md).
- **Fewer tokens.** Removing the duplicate tool list saves its length on every model call; the longer descriptions add back less than that.
- **The sample is small.** The verified-rate difference is within noise. The decision rests on "no loss" plus the token saving.
