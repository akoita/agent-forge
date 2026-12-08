# ADR-038: Several Projects Open in One Studio

- **Status:** Accepted
- **Date:** 2026-12-08
- **Issues:** [#468](https://github.com/akoita/agent-forge/issues/468)
- **Deciders:** `@akoita`
- **Builds on:** [RFC-009](../rfcs/009-multi-project-workspaces.md) (step 1, with the per-project signal from step 2)

## Context

Studio held one folder. Opening another replaced it and stopped the old folder's idle sandboxes, so its conversations and running agents dropped out of view. Users work across several repositories in a day and want each one open, with the one on screen as the agents' context.

## Decision

1. **The bridge keeps a set of open projects.** `WorkspaceHolder` maps each resolved folder to its `WorkspaceBridge`. `POST /workspace/open` adds a project and makes it the default; it no longer stops other folders' sandboxes. `POST /workspace/projects/close` removes one and stops its idle sandboxes. At most 12 are open.
2. **Each request names its project.** HTTP requests send `X-Agent-Forge-Project` (URL-encoded path); WebSockets and image URLs send the `project` query parameter. A middleware binds the project in a context variable for the request, so existing routes resolve `workspace.root` per request without new arguments. A name that is not an open project gets `409`; naming never opens a folder. No name means the default project.
3. **ACP is unchanged.** Sessions already carry their folder as `cwd`, so one ACP connection per project view is enough.
4. **Studio mounts one view per open project.** `StudioRoot` keeps every project's `StudioApp` mounted and hides all but the one on screen. Hidden views keep their state and connections, but give up the keyboard, theme and sandbox polling. All views share one browser sign-in: a project client reuses the tab's CSRF token instead of rotating the session cookie.
5. **The switcher shows proof, not just names.** Each tab carries one signal (waiting for you, working, last check passed or failed), and the Projects board lists each project's agent state, latest check and files to review. Recent projects come from the layout file's folder order.

## Consequences

- Background agents keep running and an approval they need shows on their tab.
- Single-project clients and the e2e mocks keep working through the default project.
- Memory grows with open projects, since each keeps its editor and connections; the cap of 12 bounds it.
- The bridge does not persist open projects. A page that stays open through a bridge restart reopens each project when it signs in again; a new page starts with the `--workspace` folder. RFC-009 step 2 can persist them.
- The header name differs from RFC-009's draft `X-AF-Project`, to match the bridge's other names.
