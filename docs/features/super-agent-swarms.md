# Super-Agent swarms

Run several Super-Agent threads on one goal under one cost and time cap, and integrate one result (`experimental`).

## What it does

A swarm runs several threads on one goal and ends in one integration ([RFC-007](../rfcs/007-agent-swarms.md)). Swarms are off by default. Turn them on in one of two ways:

- **In Studio, for one folder:** open the Super-Agent, click the **Swarms** chip in its header, then **Turn on swarms**. Studio remembers the choice for that folder, and it wins over the config. The chip also lists the folder's swarms.
- **For every folder:** set `super_agent.swarms_enabled = true` in `agent-forge.toml`.

The change applies from your next message to the Super-Agent.

With swarms on, the Super-Agent gets six more tools and follows the bundled `swarm` skill ([`agent_forge/skills/swarm/SKILL.md`](../../agent_forge/skills/swarm/SKILL.md)) on when to swarm and which pattern fits. Four patterns can be started today: `best_of_n` (several attempts, keep one), `split` (disjoint parts, merge all), `review` (read-only critics, one checked report) and `hypothesis` (investigators test possible causes of a failure).

## How to use it

Ask the Super-Agent chat in Studio for several attempts, or for a goal with independent parts. It proposes a swarm plan; you approve it on a card that shows the members, their models, the estimated cost and the caps.

| Tool | What it does | Asks you first |
| --- | --- | --- |
| `start_swarm` | Starts a swarm from a plan: title, goal, pattern, and `count` with shared `instructions` or a `members` list | Yes. The card shows the members, models, estimated cost and the hard caps |
| `wait_for_swarm` | Waits until the members finish or a cap stops the swarm, then returns one digest | No |
| `read_swarm` | Reads one swarm with its candidates, or lists all swarms | No |
| `cancel_swarm` | Stops the members and removes their branches | No |
| `integrate_swarm` | `best_of_n`: merges the member you chose and discards the others. `split`: merges the swarm branch with every part. `review` and `hypothesis`: start one fix thread from the claims that hold or the supported hypotheses | Yes, always, even with `approval_mode = "auto"` |
| `list_swarm_plans` | Lists the saved plans in `.agent-forge/swarms/` | No |

The estimate assumes each member uses up to `super_agent.default_ticket_max_tokens`, with a tenth of them as output, priced at the member's model rate. If a model has no known price, the card says the cost is unknown. The cost cap (`swarm_default_max_cost_usd`, $1 by default) stops the swarm whatever the estimate says.

### Saved plans

Keep a reusable plan in `.agent-forge/swarms/<name>.yaml`, with the fields `start_swarm` takes. Ask the Super-Agent to run it by name; fields it passes, such as a new goal, replace the saved ones, and the approval card still shows the estimate.

```yaml
title: Debug a failing test
pattern: hypothesis
goal: tests/test_api.py fails on CI only
hypotheses: [The test depends on the time zone, A fixture leaks state between tests]
```

## Split swarms

A `split` swarm runs disjoint parts of one goal in parallel and merges them once ([#396](https://github.com/akoita/agent-forge/issues/396)). Each member names the files it may change in `scope_globs`. A member can list earlier members in `depends_on`.

```mermaid
flowchart LR
  plan["Plan: parts with scopes"] --> valid{"Valid?"}
  valid -- "overlap without depends_on,<br/>or one long chain" --> refused["Refused: fix the plan<br/>or use one thread"]
  valid -- yes --> run["Parts without depends_on<br/>start at once"]
  run --> partcheck["Each part runs its own<br/>check_command, if any"]
  partcheck --> merge["Each ready part merges onto<br/>the swarm branch, in order"]
  merge -- conflict --> restart["Restart that part once<br/>from the swarm branch"]
  restart --> merge
  merge --> dependents["Dependent parts start<br/>from the swarm branch"]
  dependents --> merge
  merge -- all merged --> check["Whole-goal check<br/>on the swarm branch"]
  check -- passed or no command --> ready["Ready: you merge once"]
  check -- failed --> failed["Failed: swarm branch kept"]
```

- **Plan checks:** every part needs a scope. Two parts whose scopes can touch the same files must be ordered with `depends_on`. A plan where every part depends on the previous one is refused: run it as one thread. `stop_after_ready` is refused, since every part is needed.
- **Part checks:** a part never runs the folder's whole check, because other parts' tests fail until those parts land ([#448](https://github.com/akoita/agent-forge/issues/448)). Give a part a `check_command`, such as `python -m pytest tests/test_text.py`, to check it alone in a sandbox. Without one, the part is ready but marked unchecked, and the whole-goal check is its only gate.
- **Swarm branch:** `agent-forge/super/<swarm id>`. Parts merge onto it in a temporary checkout, so your checkout is untouched until you merge.
- **Conflicts:** a part that conflicts with the merged parts restarts once from the swarm branch, with a note naming the files. A second conflict stops the swarm.
- **Whole-goal check:** the folder's check command runs on the swarm branch's whole change, in a sandbox. With no command, the swarm is ready but marked unchecked. When the check fails, the swarm fails and keeps its branch for review.
- **A failed part** stops the swarm, because the goal needs every part. Member branches and the swarm branch are removed.

## Review swarms

A `review` swarm looks at your folder with read-only reviewers, then tries to disprove each claim before reporting it ([#397](https://github.com/akoita/agent-forge/issues/397)). Use it before merging a change, or to question a design. Nothing is written to your folder.

```mermaid
flowchart LR
  plan["Plan: one reviewer per lens"] --> reviewers["Reviewers read the folder<br/>and list claims as JSON"]
  reviewers -- "none readable" --> failed["Failed"]
  reviewers --> dedupe["Merge duplicate claims"]
  dedupe -- "no claims" --> clean["Ready: nothing to report"]
  dedupe --> refuters["One refuter per claim<br/>tries to disprove it"]
  refuters --> report["Ready: report of claims<br/>that hold"]
  report -- "you approve" --> fix["One fix thread"]
```

- **Lenses:** each reviewer looks through one lens: `correctness` (default), `tests`, `security` or `performance`. The plan lists them in `lenses`, one reviewer each.
- **Read-only:** reviewers and refuters get only `read_file`, `list_directory`, `search_codebase` and `git_diff`, and run on your checkout as it is, uncommitted changes included. They cannot run commands or change files.
- **Claims:** a reviewer must point to the code for each claim, with a file, line and reason. A reviewer whose reply has no readable claims list is marked `unreadable`; if no reviewer is readable, the swarm fails.
- **Refuters:** each claim, up to `swarm_review_max_claims` (6 by default), gets one refuter on the same model. Its verdict is `holds`, `refuted` or `unclear`. Refuted claims stay in the report but are not passed on. `refute: false` in the plan skips this step and marks claims `unchecked`.
- **Fix thread:** integrating a review swarm starts one ordinary thread whose instructions list the claims that were not refuted. That thread changes code like any other.

## Hypothesis swarms

A `hypothesis` swarm looks into an unclear failure, one possible cause per member ([#398](https://github.com/akoita/agent-forge/issues/398)). Ask the Super-Agent "why does this test fail?" and it proposes 2 to 4 hypotheses.

- **Investigators** get `read_file`, `list_directory`, `search_codebase`, `git_diff` and `run_shell`, so they can run the tests. They have no file-editing or git-writing tool.
- **Isolation:** each investigator runs in its own worktree from your branch's last commit, in the usual `--network none` sandbox. The worktree is removed when it ends, with any change it made. Your checkout is never touched, and uncommitted changes are not seen.
- **Verdicts:** each ends with `supported`, `rejected` or `inconclusive`, the evidence (what it ran and read), and a suggested fix. The swarm is `ready` with this report even when every hypothesis was rejected.
- **Fix thread:** integrating starts one ordinary thread from the supported hypotheses and their evidence. With none supported, there is nothing to fix; ask for new hypotheses.

## The judge

When a best-of-N swarm finishes, a judge recommends one ready member, comparing members two at a time through the RFC-006 `DecisionPolicy`. You still choose, unless the plan says `select: auto` and the judge is confident enough. See [the swarm judge](super-agent-swarm-judge.md) for how it votes, what it reads and how to measure it.

## In Studio

A started swarm shows as one card in the Super-Agent chat, with every member's model, status, tokens and cost under a bar of cost against the cap.

- **Best-of-N:** **Compare** opens the ready members side by side: check result, change size, the worker's note, the patch, and a **Judge's pick** badge with its confidence and reason. Choose one, then **Merge**; Studio discards the others.
- **Split:** the view shows each part's order, whether it is on the swarm branch, the whole-goal check, and **Merge all parts**.
- **Review and hypothesis:** the view lists each claim or hypothesis with its verdict and evidence, and **Start a fix thread**.
- **Stop swarm** cancels a swarm at any point. **Show swarms** in the command palette opens the newest swarm, and the **Swarms** row above the chat lists them all.

| Swarm HTTP route | Purpose |
| --- | --- |
| `GET /workspace/super/swarms` | Every swarm of the folder, and whether swarms are on |
| `GET /workspace/super/swarms/{id}` | One swarm, with its best-of-N candidates once it is selecting or ready, a split swarm's `branch` and `check`, or a review or hypothesis swarm's `report` |
| `POST /workspace/super/swarms/{id}/select` | Choose a member (`{"thread_id": "tkt-..."}`) |
| `POST /workspace/super/swarms/{id}/judge` | Ask the judge again |
| `GET /workspace/super/swarms/selection-log` | The judge's pick next to the final pick, one row per judged swarm |
| `POST /workspace/super/swarms/{id}/integrate` | Merge the chosen member (best-of-N) or the swarm branch (split), or start the fix thread (review, hypothesis) |
| `POST /workspace/super/swarms/{id}/cancel` | Stop the swarm |

## How to test it

```bash
pytest tests/unit/test_super_swarms.py tests/unit/test_swarm_judge.py tests/unit/test_swarm_split.py tests/unit/test_swarm_review.py tests/unit/test_swarm_hypothesis.py tests/unit/test_swarm_plans.py tests/unit/test_decisions.py -v
(cd apps/studio && npx vitest run src/__tests__/SwarmCard.test.tsx && npx playwright test e2e/swarms.spec.ts)
```

To compare the patterns with a single session at matched cost, run the swarm eval. It needs Docker for the hidden-test checks. `--dry-run` uses scripted workers and spends nothing; without it, every run stops at `--max-usd`.

```bash
python -m agent_forge.eval.swarm_eval --dry-run --max-usd 1 --output-dir /tmp/swarm-eval
python -m agent_forge.eval.swarm_eval --max-usd 2 --model claude-haiku-5-5 --output-dir docs/eval/swarms
```

## Limits

- Experimental and off by default (`super_agent.swarms_enabled`).
- A review or investigation is only as good as its model: refuters cut false claims but do not find missed ones.
- In the [December 2026 pilot eval](../eval/swarms-2026-12.md), no pattern beat a single session retried at the same cost by a margin the sample could show, so every pattern stays experimental and opt-in.
- Split parts are each checked with the whole test suite, so a part fails while another part's tests still fail ([#448](https://github.com/akoita/agent-forge/issues/448)).

## Related

- [Super-Agent orchestration and declarative systems](super-agent-and-systems.md)
- [RFC-007: Agent Swarms in the Super-Agent](../rfcs/007-agent-swarms.md) and [ADR-035](../adr/035-agent-swarms-pattern-runtime.md)
- [RFC-006: Super-Agent session supervisor](../rfcs/006-super-agent-session-supervisor.md) (`DecisionPolicy`)
- [Configuration](../configuration.md) (`[super_agent]` swarm and decision settings)
