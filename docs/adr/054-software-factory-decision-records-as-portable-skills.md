# ADR-054 — Software Factory decision records ship as portable skills

- **Status:** Accepted (2026-12-17)
- **Date:** 2026-12-17
- **Deciders:** `@akoita`
- **Tracking issue:** [#704](https://github.com/akoita/agent-forge/issues/704)

## Context

[ADR-053](053-software-factory-offline-impact-and-evidence.md) piloted an evaluator that reopens decisions when a declared fact changes. Its stop rule was met: it surfaced no review that normal review missed ([dogfood report](../eval/software-factory-dogfood-2026-12.md)).

The pilot tested detection inside a change, which review and tests already cover. The need it left open sits around the change: why the product exists, what to build next, whether a release did its job, and when to stop. A solo developer or small team often never takes those decisions explicitly.

## Decision

The Software Factory continues as **decision records prepared by an agent and decided by a named person**. It splits in two parts.

```mermaid
flowchart LR
    subgraph Toolkit["agent-toolkit: product plugin"]
        Skill["product-file skill"]
        Records["Decision records<br/>(Markdown)"]
        Skill -->|"drafts, challenges, checks"| Records
    end
    subgraph Forge["Agent Forge"]
        Run["Verified Run report"]
        Eval["plugins/software_factory<br/>(optional evaluator)"]
    end
    Person["Named owner"] -->|"decides"| Records
    Records -.->|"cites as evidence"| Run
    Eval -.->|"reads"| Run
```

| Part | Home | Why there |
| --- | --- | --- |
| Record format, record types and the skill that prepares them | [`akoita/agent-toolkit`](https://github.com/akoita/agent-toolkit), plugin `product`, skill `product-file` | The records apply above any coding agent. The toolkit already ships skills to Claude Code, Codex and Agent Forge. |
| Evidence that a check passed for an exact change | Agent Forge: Verified Run, and the optional evaluator in `plugins/software_factory/` | Execution and verification are what this runtime provides. |

Rules for both parts:

1. **Prepare, do not decide.** The agent drafts, argues the opposite case and gathers evidence. A person sets a record to decided.
2. **Each record names its owner, audience, limits and review date.**
3. **Records borrow vocabulary from recognised standards** (TOGAF ADM, ISO/IEC/IEEE 12207, ITIL, NIST SSDF) in a just-enough form. They say "aligned with", never "compliant".
4. **One record type at a time.** Each is tried by hand first and kept only if it leads to a decision a plain checklist did not.
5. **No change to `agent_forge/*`.** Agent Forge loads the skill through [Agent Skills](../features/agent-skills.md).

## Alternatives

| Option | Why not |
| --- | --- |
| Grow `plugins/software_factory/` with the record types | Ties a workflow that suits any agent to one runtime, and the plugin folder is not part of the installed package. |
| Put record handling in the core | Breaks the domain-agnostic core ([ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md)). |
| Stop the Software Factory | The pilot disproved change-level detection, not the need for explicit product decisions. |

## Consequences

- The Software Factory is usable without Agent Forge. Agent Forge adds verified evidence that records can cite.
- Work is tracked in two repositories. Epic [#704](https://github.com/akoita/agent-forge/issues/704) links both.
- The ADR-053 evaluator stays a documented experiment. It gains no gate, signing or UI unless a record trial shows the need.
- The [feature page](../features/software-factory.md) states which record types exist today.

## Exit criteria

Stop a record type when its trial shows the record added nothing to a plain checklist, or cost the owner more time than the decision was worth. Stop the whole approach if the first three record types all stop.
