# Agent Forge — AI Agent Coding Standards

> This file is read by every AI coding assistant working in this repo
> (Claude Code, Codex CLI, Gemini Code Assist, GitHub Copilot, etc.).
> `CLAUDE.md` imports this file via `@AGENTS.md` — there is one source of truth.
> Keep it concise and current. Tool-specific configuration lives in
> `.codex/config.toml`, `.codex/hooks.json`, and `.claude/settings.json`.

## 1. Mission & direction

Agent Forge is a **small, measurable, high-correctness coding harness**: an open,
model-agnostic, self-hostable agent runtime with verified results and enforced
policy. The **Super-Agent**, subagents, and `system.yaml` deployments are opt-in
and experimental until live results support them. Every change must preserve
the compact, domain-agnostic core and improve correctness, measurability,
safety, or operability.

- **Product references:** [vision](docs/vision.md) and [strategy](docs/strategy.md).
- **Canonical roadmap:** `docs/roadmap.md`
- **Architecture direction:** `docs/adr/002-harness-first-reset.md` (harness baseline), `docs/adr/031-multi-agent-cloud-platform-and-super-agent.md` (multi-agent systems & Super-Agent architecture), and `docs/adr/032-evidence-gated-orchestration-and-core-package-boundary.md` (current order of work and package boundary)

For a substantive change, link the vision or strategy objective and its
verification evidence in the issue or PR. Update the reference when an
accepted decision changes direction. Use an RFC to compare options for
significant changes and an ADR in `docs/adr/` to record accepted architectural
decisions. Follow the [reference maintenance guide](docs/strategy.md#maintain-the-references).

**Quality gates for every substantive change** (state each in the PR body):

1. **Evidence** — benchmark/eval results, or an explicit `N/A` with a reason.
2. **Boundary check green** — `python scripts/check_boundaries.py` passes.
3. **ADR** — architecture-affecting decisions get an ADR in `docs/adr/`.
4. **Docs in the same branch** — behavior changes ship with their doc updates.
5. **User guide in the same PR** — a change people can see in Studio, the
   desktop app or the terminal updates [`docs/guide/`](docs/guide/README.md),
   for readers new to the project ([how](docs/engineering/update-user-guide.md)).
   `scripts/check_user_guide.py` fails in CI otherwise.

---

## 2. Change delivery & git workflow

This section is the single source of truth for git authority. There is exactly
one merge policy, stated once below.

- **Never push to `main`.** All work happens on a feature branch. Naming:
  - `feat/<issue-number>-<short-description>` — features
  - `fix/<issue-number>-<short-description>` — bug fixes
  - `docs/<issue-number>-<short-description>` — documentation
  - `refactor/<short-description>` — refactoring
  - `test/<short-description>` — test additions
- **Commit and push autonomously on a feature branch.** No per-commit approval
  is needed. Use [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat(#N): ...`, `fix(#N): ...`) and keep commits atomic.
- **Open PRs autonomously**, targeting `main`, referencing the issue
  (`Closes #N`). The PR body follows the template: evidence, benchmark impact,
  boundary analysis, rollback.
- **MERGE GATE:** merging requires **CI green AND developer approval**. A
  developer's *standing approval* (pre-authorizing merges for a task or
  session) satisfies the approval half — record that standing approval in the
  PR. Absent standing approval, request review and stop; do not merge.
- **Never force-push `main`.** Force-push feature branches only when necessary.
- **Use git worktrees for parallel tasks** so concurrent branches stay
  isolated, and remove any linked worktree once its PR merges or closes
  (`git worktree remove <path>` then `git worktree prune`).
- **Clean up after merge** — pass `--delete-branch` when merging
  (`gh pr merge <N> --squash --delete-branch`; GitHub `delete_branch_on_merge`
  is enabled). Remove the task's linked worktree before deleting its branch,
  delete the merged local branch (`git branch -d <branch>`, or `git branch -D
  <branch>` once confirmed `MERGED` after a squash merge), prune stale remote
  refs (`git fetch --prune origin`), realign local `main`, and run
  `python3 scripts/cleanup_git.py --apply`.

Use the workflows in `.agents/workflows/start-issue.md` and
`.agents/workflows/finish-issue.md`.

---

## 3. No hardcoded configuration

**Never hardcode** URLs, ports, secrets, API keys, or environment-dependent
values in source.

- **Use environment variables** with a sensible local-dev fallback
  (`os.environ.get("GEMINI_API_KEY")`), never a literal key or URL.
- **Load config through `agent_forge.config`** (`load_config()`) — do not
  redeclare config per file.
- **Never commit secrets.** Keys, tokens, and credentials come from the
  environment. `.env` is gitignored.
- **Document new env vars** in [docs/configuration.md](docs/configuration.md)
  alongside the `agent-forge.toml` defaults.

| Prefix              | Purpose                              | Example                            |
| ------------------- | ------------------------------------ | ---------------------------------- |
| `AGENT_FORGE_`      | Application configuration            | `AGENT_FORGE_AGENT_MAX_ITERATIONS` |
| `GEMINI_API_KEY`    | LLM provider key (direct, no prefix) | `GEMINI_API_KEY`                   |
| `OPENAI_API_KEY`    | LLM provider key (direct, no prefix) | `OPENAI_API_KEY`                   |
| `ANTHROPIC_API_KEY` | LLM provider key (direct, no prefix) | `ANTHROPIC_API_KEY`                |

---

## 4. Domain-agnostic core — extension-first

Agent Forge's core is a **generic coding harness**. Anything tied to a specific
use case (smart-contract auditing, web-security scanning, migration, etc.)
lives in the extension layer, never in `agent_forge/*`.

```
CORE  (agent_forge/*)        Generic: LLM adapters, ReAct loop, sandbox,
                             tools, profiles, orchestration, observability,
                             CLI, hosted-service shell.
EXTENSION LAYER              Domain features loaded at runtime:
(plugins/, skills/,          plugins/proof-of-audit/ (audit profiles,
 workflows/)                 detectors, report schemas), other domains,
                             --profiles-dir, entry_points, prompt_scope.
```

**Rules**

1. **No domain vocabulary in `agent_forge/*`.** Terms like `audit`, `solidity`,
   `severity`, `finding`, `detector`, `reentrancy`, `vulnerability` are
   audit-domain vocabulary and must not appear in core packages.
2. **Use generic abstractions in core.** A profile carries `prompt_scope`
   (generic), not `detectors`. A report is a JSON artifact, not a
   "proof-of-audit report".
3. **Deliver domain features via extensions** — profiles as YAML under a
   plugin's `profiles/` (`--profiles-dir`), tools via `agent_forge.tools` entry
   points, prompts through the generic `prompt_scope` field, workflows as
   markdown under `.agents/workflows/`.
4. **Test accordingly.** Core tests must not depend on any domain profile or
   plugin existing; domain tests live with the plugin.
5. **Technology-agnostic: the model is the brain.** Do not add support for a
   specific language, framework or build tool (npm, Maven, Gradle, cargo, uv,
   ...) to the core or Studio. Expose generic facts instead (writable folders,
   read-only host caches, network mode, proxy in `HTTPS_PROXY`) and let the
   model configure each tool, or ask the user to install one. Data tables such
   as registry hosts per ecosystem are allowed; tool-specific code is not.

**Enforcement is mechanical.** `scripts/check_boundaries.py` runs in CI.
`scripts/boundary_baseline.txt` lists the historical violations being extracted
(issue #140) — it may only **shrink**, never grow. To mark a deliberate false
positive, add `# boundary-ok` on that line.

---

## 5. Architecture conventions

**Features in the core, interfaces thin** ([ADR-063](docs/adr/063-features-in-the-core-interfaces-stay-thin.md))

The interfaces are the terminal (`agent_forge.cli`), Studio and editors
(`agent_forge.acp`, `apps/`), the Python SDK and the hosted REST API.

1. **Write a feature once, in the core,** then call it from each interface.
2. **Put in an interface only what is specific to it:** input, display,
   protocol, sign-in, layout. Never a rule, a default or a decision.
3. **Never copy logic from one interface to another.** Move it to the core
   first. `scripts/check_boundaries.py` fails when the core or another
   interface imports `agent_forge.cli` or `agent_forge.acp`.
4. **Build run settings with `build_agent_config`,** never `AgentConfig(...)`
   by hand in an interface.
5. **State in the PR which interfaces get the feature,** and why any does not.

**Python**

- **Python 3.11+** — modern syntax: `X | Y` unions, `match`, `tomllib`.
- **Async-first** — `async/await` for I/O (LLM calls, Docker, file I/O).
- **ABCs for interfaces** — providers and tools implement abstract base classes.
- **Pydantic for external data** (config, API responses); `@dataclass` for
  internal structures.

| Package                     | Purpose                                      |
| --------------------------- | -------------------------------------------- |
| `agent_forge.llm`           | LLM provider adapters (Gemini, OpenAI, etc.) |
| `agent_forge.tools`         | Built-in tools (file ops, shell, search)     |
| `agent_forge.sandbox`       | Docker sandbox management                    |
| `agent_forge.agent`         | ReAct loop, state machine, prompts           |
| `agent_forge.orchestration` | Task queue, event bus, workers               |
| `agent_forge.observability` | Structured logging, tracing, cost tracking   |
| `agent_forge_cloud` (in `packages/agent-forge-cloud/`) | Optional: hosted service, control plane, system specs; imports the core, never the reverse ([ADR-048](docs/adr/048-core-and-cloud-package-split.md)) |

**Docker / sandbox** — containers run `--network none` by default; never pass
API keys into the sandbox; resource limits (`--cpus`, `--memory`,
`--pids-limit`) are mandatory; all file ops stay within `/workspace`.
Interactive sessions may run agent commands on the host only in a folder the
user marked trusted, with approvals on every command and API keys scrubbed
([ADR-033](docs/adr/033-execution-targets-for-interactive-sessions.md)).

---

## 6. Testing standards

| Pattern                       | Purpose                                      | Runner                  |
| ----------------------------- | -------------------------------------------- | ----------------------- |
| `tests/unit/test_*.py`        | Pure unit tests — no Docker, no external I/O | `make test-unit`        |
| `tests/integration/test_*.py` | Tests with real Docker containers            | `make test-integration` |
| `tests/e2e/test_*.py`         | Full agent run on sample repos               | `make test` (all)       |

**Rules**

1. **Mock LLM responses, not tools.** Test tools against a real sandbox where
   possible; use recorded/cached LLM responses (VCR pattern) for determinism.
2. **Use `pytest` fixtures** for sandbox setup/teardown — no manual setup in
   the test body.
3. **Never mock the sandbox in integration tests** — they exist to verify real
   Docker interactions.
4. **Use `respx`** for HTTP mocking in LLM adapter unit tests.
5. **e2e and eval tests must assert outcomes.** A "fix" test asserts the patch
   exists/applies and verification passes. Asserting only exit codes or "the
   agent ran" is not acceptable.

Runners: `make test-unit`, `make test-integration`, `make test` (all + coverage).

---

## 7. Code quality

- Run `make check` before opening a PR (`make lint`,
  `scripts/check_boundaries.py`, `scripts/check_module_size.py`,
  `scripts/check_release.py`,
  `scripts/docs_check.py`, `scripts/check_readme.py`,
  `scripts/check_user_guide.py`, and `make test-unit`).
- **Keep `README.md` a short visitor page** (under 150 lines, checked in CI):
  a pitch, a minimal quick start, and links. Put how-to steps in
  `docs/getting-started.md` or `docs/features/`, not the README.
- Run `make format` (`ruff format`) to auto-format.
- Runtime pins: Python `3.13` (`.python-version`) and Node `22` (`.nvmrc` for `apps/studio/` and `apps/desktop/`).
- All public functions and methods have **type hints**.
- Use **Google-style docstrings** for public APIs.
- Follow [Conventional Commits](https://www.conventionalcommits.org/) for
  all commit messages.

### When you are changing X, read Y

| Task | Guide / Reference |
| --- | --- |
| Adding a built-in tool or LLM provider | [docs/engineering/add-tool-or-provider.md](docs/engineering/add-tool-or-provider.md) |
| Adding a domain extension or profile | [docs/engineering/add-extension-or-profile.md](docs/engineering/add-extension-or-profile.md) |
| Changing something users see in Studio or the terminal | [docs/engineering/update-user-guide.md](docs/engineering/update-user-guide.md) |
| Branching, verifying, and shipping a PR | [docs/engineering/verify-and-ship-change.md](docs/engineering/verify-and-ship-change.md) |
| Finding documentation or updating features | [docs/README.md](docs/README.md) · [docs/features/README.md](docs/features/README.md) |
| Cutting a tagged release | [RELEASING.md](RELEASING.md) |

---

## 8. Private strategy and decisions

This repository is public. Private business content goes to Linear, never here.

| Content | Where it lives |
| --- | --- |
| Strategy, positioning, competitive or market analysis, pricing, funding | Linear project **Agent Forge: Strategy & positioning** |
| Legal, security-review and go or no-go decisions, and their reasoning | Linear |
| Candid assessments of the project and decision drafts not ready to publish | Linear |
| Engineering tasks, bug reports, RFCs, architecture ADRs | GitHub issues and `docs/` |
| Public vision, strategy and roadmap | `docs/` |

**Rules**

1. **Every public surface counts.** Files, commit messages, PR titles and
   bodies, issues, milestones and comments are public, and GitHub keeps their
   edit history.
2. **Store private content in Linear.** Use a document for analysis and a
   Linear issue when the maintainer must decide something.
3. **Refer to a Linear item by its ID only** (for example `ABO-50`). Do not
   paste its URL or quote its content in public text.
4. **Split mixed decisions.** Write the public ADR with the technical context
   and consequences. Keep the business rationale in Linear.
5. **When unsure, treat the content as private** and ask the maintainer.

<!-- agent-toolkit:writing-policy -->

## Writing documentation

Write each document for one named reader and one task. Hold it to three tests:

- **Useful:** lead with the answer, result or command. Every section helps the
  reader decide, do or verify something. Cut history, narration and what the
  code already says.
- **Concise:** one point per paragraph, at most four sentences, sentences under
  about 25 words, plain words. Use a list or table for parallel items, and
  restructure prose blocks longer than about 120 words. Source line wrapping is
  not paragraph structure.
- **Complete:** give what the reader needs to finish without asking:
  prerequisites, copy-paste-safe commands, the expected result, and what to do
  when it fails. Link to the canonical source instead of copying it.

Describe the system by concept, not as a changelog, and draw a Mermaid diagram
for each flow, state machine or component map. Split a section past about 150
lines and a page past about 4,000 words. State what is true now, label
proposals and plans, and delete stale content in the same change. When the
tests pull apart, completeness wins in procedures and concision wins in
overviews.

The full guide is the agent-toolkit `document-software` skill
(`references/writing.md`). This section is installed by its
`scripts/install_policy.py`; edit the skill, not this copy.

<!-- /agent-toolkit:writing-policy -->
