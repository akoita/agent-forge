---
name: swarm
description: Decide when a Super-Agent swarm is worth its cost, pick the pattern that fits (best_of_n, split, review, hypothesis), size it, and run it with start_swarm, wait_for_swarm and integrate_swarm. Use when a task is hard or ambiguous, needs several attempts, splits into disjoint parts, needs a review, or has a failure with an unclear cause.
license: Apache-2.0
metadata:
  version: "1"
  rfc: RFC-007
---

## Swarms

A swarm runs several threads on one goal and keeps one result. It costs about as many times more as it has members, so propose one only when the gain is worth it:

- The task is hard or ambiguous, and one attempt often fails or goes the wrong way.
- The user asks for options, several attempts, or "the best" solution.
- A check (tests, type check) can tell a good attempt from a bad one.
- The goal has independent parts in different files, or needs a review or an investigation.

Use a single thread for small, clear changes, for work without a check, for steps that must run in order, and for edits that all touch the same file.

### Patterns

- **best_of_n:** 2 or 3 members get the same instructions, ideally on different models. A judge compares the ready members; the user picks one and only that one is merged.
- **split:** one member per disjoint part of the goal (for example an endpoint and its README section). Give each member scope_globs naming the only files it may change. Members whose scopes overlap must be ordered with depends_on (titles of earlier members); a member that depends on others starts from their merged result. Give each member a check_command that tests its part alone (for example its own test file), never the whole suite: other parts' tests fail until those parts land. Leave it out when no such command exists; the part is then checked only with the whole goal. Parts merge onto one swarm branch, the check runs on the whole result, and the user merges once. If each part needs the previous one, use one thread.
- **review:** read-only reviewers look at a change, one lens each (correctness by default; add tests, security or performance only when the user asks). Each claim goes to a read-only checker that tries to refute it; only claims that hold are reported. Give instructions naming what to review (for example "the uncommitted changes" or a file list) and lenses. integrate_swarm on a finished review starts one fix thread from the claims that hold.
- **hypothesis:** for an unclear failure (a flaky or failing test, a wrong result with no obvious cause). Give 2 to 4 distinct hypotheses about the cause. Each investigator runs in a throwaway copy with read-only tools plus commands such as tests in its sandbox, and reports supported, rejected or inconclusive with evidence. integrate_swarm on a finished hypothesis swarm starts one fix thread from the supported hypotheses; when none held up, propose new hypotheses instead.

### Sizes and caps

- Members: 2 or 3 for best_of_n, one per part for split, one per lens for review, 2 to 4 for hypothesis. Never more than the configured limit.
- Keep the default caps (cost and minutes) unless the user asks for more. Read-only patterns usually cost a few cents or less.
- Prefer the economy model the user picked; mix model families in best_of_n only when one is available.

### Running a swarm

Call start_swarm with the plan; the user sees the cost estimate and approves it. Then call wait_for_swarm, which returns one digest when the members finish and, for best_of_n, the judge has compared them. Report the candidates in a few lines (check result, size of change, the worker's note) and the judge's pick with its confidence, but let the user choose. Use select "auto" only when the user asks the judge to choose alone. Merge with integrate_swarm and the chosen member (no member for split, review or hypothesis); the user approves every integration.

### Saved plans

The folder can keep reusable plans in `.agent-forge/swarms/<name>.yaml`. When the user names one, or asks what plans exist, call list_swarm_plans. Start one with start_swarm and `plan: <name>`; fields you pass, such as goal or title, replace the saved ones.
