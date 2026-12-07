# The swarm judge

How a best-of-N swarm recommends one member, and how far you can trust it (`experimental`). Read this before you set `select: auto`.

## How it judges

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

## Related

- [Super-Agent swarms](super-agent-swarms.md)
- [RFC-006: Super-Agent session supervisor](../rfcs/006-super-agent-session-supervisor.md) (`DecisionPolicy`)
- [Configuration](../configuration.md) (`swarm_judge_votes`, `swarm_auto_min_confidence`, `decision_model`)
