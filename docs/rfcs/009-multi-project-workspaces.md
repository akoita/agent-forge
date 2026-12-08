# RFC 009 — Multi-project workspaces in Studio

**Status:** Accepted · 2026-12-06 (approved by the maintainer). Step 1 shipped with [ADR-038](../adr/038-multi-project-studio.md).
**Related:** [RFC-004](004-studio-web-and-electron-editor.md), [RFC-006](006-super-agent-session-supervisor.md), [RFC-007](007-agent-swarms.md), [ADR-033](../adr/033-execution-targets-for-interactive-sessions.md), issue [#434](https://github.com/akoita/agent-forge/issues/434)

**Reader:** the maintainer deciding whether and how one Studio should hold several folders at once.

**Recommendation:** let one Studio bridge keep several folders open as **projects**. A project registry replaces the single open workspace. Each project keeps its own sandbox, sessions, approvals and Super-Agent ledger, exactly as one folder does today. Studio shows open projects as tabs in the top bar and in a switcher drawer sorted by what needs attention. Ship in three steps: project tabs, then the switcher drawer, then a cross-repo Super-Agent goal that starts one thread per linked repo. Keep the cross-repo goal experimental until a live run shows it saves the user work.

## Contents

- [Problem](#problem)
- [Goals and non-goals](#goals-and-non-goals)
- [Proposal](#proposal)
- [Alternatives](#alternatives)
- [Boundaries and safety](#boundaries-and-safety)
- [Delivery plan](#delivery-plan)
- [Verification](#verification)
- [Open questions](#open-questions)

## Problem

Studio holds one folder. `WorkspaceHolder` keeps a single `WorkspaceBridge`. Opening another folder replaces it and stops idle sandboxes bound to the old folder (`WarmSandboxPool.close_other_workspaces`).

People who work across several repositories pay for this in three ways:

- **Lost context.** Switching folders drops the open conversation view, the processes tray and the preview. An agent still running in the old folder becomes invisible.
- **Missed approvals.** A paused turn in another folder waits until the user happens to reopen that folder.
- **No cross-repo goals.** A change that spans an API, its web client and its SDK needs three separate Super-Agent chats, and the user stitches the results together by hand.

The Stitch redesign for #434 drew three screens for this: project tabs in the top bar, a switcher drawer for six repositories, and a cross-repo Super-Agent. Those screens are new features, so this RFC compares options before any code.

## Goals and non-goals

**Goals**

- Keep several folders open in one Studio, each with live agent state.
- Show which project needs the user (an approval, a failed check, a finished thread) without opening it.
- Let one Super-Agent goal start work in several linked repositories and report one result.

**Non-goals**

- One sandbox that mounts several repositories. Isolation stays one folder per sandbox.
- A shared conversation across projects. Each project keeps its own sessions.
- Multi-root editing in the editor (VS Code workspace files). The editor shows one project at a time.

## Proposal

### Concepts

| Concept | Meaning |
| --- | --- |
| **Project** | One open folder with its own `WorkspaceBridge`, sessions, sandbox leases, approvals, layout and Super-Agent ledger. Identified by its resolved path. |
| **Project registry** | Replaces `WorkspaceHolder`. Holds the open projects, the active one, and a cap on how many may run agents at once. |
| **Attention summary** | A small per-project status: running turns, pending approvals, last verification, branch, forwarded ports, threads that need the user. |
| **Linked repos** | A set of projects that one Super-Agent goal may start threads in. |

```mermaid
flowchart LR
    UI["Studio (browser)"] -->|"X-AF-Project header\nor /projects/{id}/..."| Reg["Project registry"]
    Reg --> P1["Project: petstore\nbridge · sessions · sandbox · ledger"]
    Reg --> P2["Project: forge-cli\nbridge · sessions · sandbox · ledger"]
    Reg --> P3["Project: billing-api\nbridge · sessions · sandbox · ledger"]
    Reg -->|"attention events"| UI
```

### Bridge

- **Registry.** `ProjectRegistry` holds `dict[project_id, Project]`. `POST /workspace/open` adds a project and makes it active, instead of replacing the folder. `POST /projects/{id}/close` stops its sessions and sandboxes.
- **Routing.** Every `/workspace/*` route resolves the project from an `X-AF-Project` header. With no header it uses the active project, so today's single-folder clients keep working.
- **Sessions.** ACP sessions already carry a `work_dir`. A session belongs to the project that owns that folder. Approval requests carry the project id.
- **Sandboxes.** `close_other_workspaces` becomes `close_project`. The warm pool keeps leases per project, bounded by a global cap (proposed: 3 warm sandboxes). Opening a project never stops another project's running sandbox.
- **Attention feed.** A new `_agentforge/projects/attention` notification sends the attention summary whenever it changes. `GET /projects` returns the same data on load.
- **Persistence.** `studio-layout.json` gains the list of open projects and their order, so a reload restores the tabs.

### Studio

- **Project tabs.** Each open project shows as a tab in the top bar with its name, branch and one status chip: Running, Approve, Failed or Ready. A tab with an approval also shows an Approve button that opens the approval card in that project.
- **Switcher drawer.** Past four projects, the tabs collapse into a "6 open" chip that opens a drawer. The drawer groups projects into Needs attention, Running and Idle, and shows ports, branch and the last check for each.
- **Switching.** Switching a project swaps the explorer, editor tabs, agent panel and trays to that project's state. Nothing in the other projects stops.
- **Status bar.** Shows "3 projects open · 1 running · 1 approval".

### Cross-repo Super-Agent

- The user links projects to a Super-Agent chat ("Add repo"). The chat header shows the linked repos.
- For a cross-repo goal, the supervisor writes a plan with one member thread per repo, reusing the RFC-007 swarm runtime with a new **span** pattern. Each member is an ordinary RFC-006 thread: its own worktree, sandbox and check in its own repo.
- After every member is ready, an optional **contract check** runs a command the user named (for example the web client's tests against the API branch). It runs in a fresh sandbox of one repo, with the other repos' branches available read-only.
- Integration stays per repo: one pull request or merge per repo, following each folder's "When a thread is done" setting. The cross-repo card links them.

## Alternatives

| Option | Benefit | Cost | Verdict |
| --- | --- | --- | --- |
| **A. Several Studio windows**, one bridge each on its own port | No code. Full isolation. | No shared attention view; an approval in a background window is still missed. Several tokens and ports to manage. | Keep as the fallback; does not meet the goals. |
| **B. One bridge, project registry** (proposed) | One view of every project. Reuses the per-folder pieces. | The registry touches every workspace route; tests must cover project routing. | **Recommended.** |
| **C. One bridge per project behind a launcher bridge** | Strong process isolation. | A proxy layer, more processes and more memory; harder to share the Super-Agent across repos. | Revisit if one bridge cannot hold the load. |
| **D. Multi-root workspace** (one sandbox mounts several repos) | Simplest cross-repo edits. | Breaks one-folder-per-sandbox isolation and widens what an agent can touch. | Rejected: weakens isolation. |

## Boundaries and safety

- **Isolation is unchanged.** A sandbox mounts one project. Cross-repo threads never share a sandbox; the contract check mounts other repos read-only.
- **Approvals name the project.** Every approval card and tab chip shows the project name, so a user never approves a command in the wrong repo.
- **Trusted-host mode stays per folder** ([ADR-033](../adr/033-execution-targets-for-interactive-sessions.md)). Linking a repo to a cross-repo goal does not make it trusted.
- **Resource caps.** A global cap on warm sandboxes and running turns keeps several projects from exhausting the host. A project over the cap queues its turn and says so.
- **Core boundary.** The registry and attention feed live in `agent_forge/acp`. Nothing domain-specific enters the core.

## Delivery plan

| Step | Scope | Done when |
| --- | --- | --- |
| 1. Registry and tabs | `ProjectRegistry`, header routing, per-project sandbox leases, top-bar tabs, restore on reload | Two folders run turns at once; switching keeps both alive; existing e2e tests pass unchanged |
| 2. Attention and drawer | Attention feed, `GET /projects`, switcher drawer, Approve from a tab | An approval in a background project shows on its tab within one second and can be answered |
| 3. Cross-repo goal | Linked repos, span pattern on the RFC-007 runtime, contract check, linked PRs | A live run changes an API and its client in two repos and opens two linked PRs, with the contract check passing |

Step 3 ships behind the Super-Agent's experimental flag, per [ADR-032](../adr/032-evidence-gated-orchestration-and-core-package-boundary.md).

## Verification

- Unit tests for project routing: a request with a project header never reads or writes another project's folder.
- Integration test with real Docker: two projects hold warm sandboxes at once, and closing one leaves the other running.
- Playwright: tabs, drawer grouping, and answering an approval in a background project.
- Live test for step 3 on two small repos with Haiku, recording cost and whether the contract check caught a mismatch.

## Open questions

1. What cap fits a laptop: 3 warm sandboxes and 2 running turns, or should it follow available memory?
2. Should closing a project with a running turn stop the turn, or keep it running headless until it finishes?
3. Should linked repos be saved per Super-Agent chat or per set of folders?
4. Does the contract check need its own approval, since it reads several repos?
