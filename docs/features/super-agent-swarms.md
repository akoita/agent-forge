# Super-Agent swarms

Run several Super-Agent threads on one goal under one cost and time cap, and integrate one result (`experimental`).

## What it does

A swarm runs several threads on one goal and ends in one integration ([RFC-007](../rfcs/007-agent-swarms.md)). Swarms are off by default; turn them on with `super_agent.swarms_enabled = true` in `agent-forge.toml`.

With swarms on, the Super-Agent gets five more tools. Four patterns can be started today: `best_of_n` (several attempts, keep one), `split` (disjoint parts, merge all), `review` (read-only critics, one checked report) and `hypothesis` (investigators test possible causes of a failure).

## How to use it

Ask the Super-Agent chat in Studio for several attempts, or for a goal with independent parts. It proposes a swarm plan; you approve it on a card that shows the members, their models, the estimated cost and the caps.

| Tool | What it does | Asks you first |
| --- | --- | --- |
| `start_swarm` | Starts a swarm from a plan: title, goal, pattern, and `count` with shared `instructions` or a `members` list | Yes. The card shows the members, models, estimated cost and the hard caps |
| `wait_for_swarm` | Waits until the members finish or a cap stops the swarm, then returns one digest | No |
| `read_swarm` | Reads one swarm with its candidates, or lists all swarms | No |
| `cancel_swarm` | Stops the members and removes their branches | No |
| `integrate_swarm` | `best_of_n`: merges the member you chose and discards the others. `split`: merges the swarm branch with every part. `review` and `hypothesis`: start one fix thread from the claims that hold or the supported hypotheses | Yes, always, even with `approval_mode = "auto"` |

The estimate assumes each member uses up to `super_agent.default_ticket_max_tokens`, with a tenth of them as output, priced at the member's model rate. If a model has no known price, the card says the cost is unknown. The cost cap (`swarm_default_max_cost_usd`, $1 by default) stops the swarm whatever the estimate says.

## Split swarms

A `split` swarm runs disjoint parts of one goal in parallel and merges them once ([#396](https://github.com/akoita/agent-forge/issues/396)). Each member names the files it may change in `scope_globs`. A member can list earlier members in `depends_on`.

```mermaid
flowchart LR
  plan["Plan: parts with scopes"] --> valid{"Valid?"}
  valid -- "overlap without depends_on,<br/>or one long chain" --> refused["Refused: fix the plan<br/>or use one thread"]
  valid -- yes --> run["Parts without depends_on<br/>start at once"]
  run --> merge["Each ready part merges onto<br/>the swarm branch, in order"]
  merge -- conflict --> restart["Restart that part once<br/>from the swarm branch"]
  restart --> merge
  merge --> dependents["Dependent parts start<br/>from the swarm branch"]
  dependents --> merge
  merge -- all merged --> check["Whole-goal check<br/>on the swarm branch"]
  check -- passed or no command --> ready["Ready: you merge once"]
  check -- failed --> failed["Failed: swarm branch kept"]
```

- **Plan checks:** every part needs a scope. Two parts whose scopes can touch the same files must be ordered with `depends_on`. A plan where every part depends on the previous one is refused: run it as one thread. `stop_after_ready` is refused, since every part is needed.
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

When a best-of-N swarm finishes, a judge recommends one ready member ([#395](https://github.com/akoita/agent-forge/issues/395)). It compares members two at a time and the winner of each pair goes on. Each pair gets `swarm_judge_votes` votes (3 by default), with the two members swapped on alternate votes so the order cannot decide.

```mermaid
flowchart LR
  ready["Ready members"] --> passed{"Any passed<br/>their check?"}
  passed -- yes --> field["Only those compete"]
  passed -- no --> all["All ready members compete"]
  field --> pairs["Pairs: N votes each,<br/>order swapped"]
  all --> pairs
  pairs --> pick["Judge's pick +<br/>confidence"]
  pick --> mode{"select"}
  mode -- "judge_then_user" --> user["You choose"]
  mode -- "auto, confident" --> chosen["Judge chooses"]
  mode -- "auto, unsure" --> user
  user --> merge["Merge needs your approval"]
  chosen --> merge
```

- **What the judge reads:** per member, the check result, change size, the worker's note and the diff (cut at 12,000 characters). Never the transcript.
- **Who answers:** each vote goes through the RFC-006 `DecisionPolicy`. A decision model (`super_agent.decision_model`, `typesafe/jev-1.14` by default) answers when `OPENROUTER_API_KEY` is set. The configured LLM answers otherwise, when the decision model fails, or when its confidence is under `decision_min_confidence`. The configured LLM is the model last picked in Studio, else `agent.default_model`.
- **Confidence:** the winner's weakest pairwise score. A tie, or a pair with no answered vote, goes to the member that passed its check, then the smaller change, then the earlier member.
- **No judge:** without any key, the record says why and you choose as before.

`select` is part of the swarm plan. `judge_then_user` (default) shows the judge's pick and you choose. `user` skips the judge. `auto` lets the judge choose alone when its confidence reaches `min_confidence` (`swarm_auto_min_confidence`, 0.8 by default); below that, you choose. Merging always asks you.

Every judgment is kept with the swarm next to your final pick. `GET /workspace/super/swarms/selection-log` exports one row per judged swarm with `judge_pick`, `final_pick` and `agreed`, so you can measure the judge before trusting `auto`.

The Super-Agent reports the judge's pick but never chooses a member on its own unless the plan says `select: auto`. The member that gets merged is the one named on the approval card you accept.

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
pytest tests/unit/test_super_swarms.py tests/unit/test_swarm_judge.py tests/unit/test_swarm_split.py tests/unit/test_swarm_review.py tests/unit/test_swarm_hypothesis.py tests/unit/test_decisions.py -v
(cd apps/studio && npx vitest run src/__tests__/SwarmCard.test.tsx && npx playwright test e2e/swarms.spec.ts)
```

## Limits

- Experimental and off by default (`super_agent.swarms_enabled`).
- A review or investigation is only as good as its model: refuters cut false claims but do not find missed ones.
- No cost-matched evidence yet that swarms beat one thread ([#400](https://github.com/akoita/agent-forge/issues/400)).

## Related

- [Super-Agent orchestration and declarative systems](super-agent-and-systems.md)
- [RFC-007: Agent Swarms in the Super-Agent](../rfcs/007-agent-swarms.md) and [ADR-035](../adr/035-agent-swarms-pattern-runtime.md)
- [RFC-006: Super-Agent session supervisor](../rfcs/006-super-agent-session-supervisor.md) (`DecisionPolicy`)
- [Configuration](../configuration.md) (`[super_agent]` swarm and decision settings)
