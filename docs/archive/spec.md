# Agent Forge — Technical Specification

> **Archived (December 2026).** This specification describes the system as first designed and is no longer maintained. For the current system read [Architecture](../architecture.md), the [feature catalog](../features/README.md) and [Configuration](../configuration.md). Run API schemas are served by the hosted service at `/openapi.json`.

> Technical contracts and module architecture for the Agent Forge runtime and hosted service.

## Chapters

| Section | Topic | Document |
| --- | --- | --- |
| § 1–3, § 12 | Executive summary, goals, system architecture, roadmap | This page |
| § 4.1–4.2 | LLM client layer (`LLMProvider`) and tool system (`Tool`, MCP) | [LLM and Tools](spec/llm-and-tools.md) |
| § 4.3–4.4 | Sandbox runtime (`Docker`/`bwrap`) and ReAct loop / ContextEngine | [Sandbox and Agent Core](spec/sandbox-and-agent.md) |
| § 4.5–4.6 | Queues, state machine, ACP, chat, subagents, Code Mode, observability | [Orchestration and Observability](spec/orchestration-and-observability.md) |
| § 5–6 | Hosted Run API schemas, TOML config schema, persistence, env vars | [Schemas and Configuration](spec/schemas-and-config.md) |
| § 7–11 | Error taxonomy, retries, security model, testing layers, deployment | [Reliability, Testing & Deployment](spec/reliability-testing-and-deployment.md) |

---

## 1. Executive Summary

**Agent Forge** is a sandboxed AI coding agent runtime that autonomously modifies codebases by orchestrating LLM reasoning with isolated tool execution. It implements the **ReAct** (Reasoning + Acting) pattern alongside programmatic **Code Mode** and bounded worktree-isolated subagents.

### Key differentiators

| Differentiator               | What it means                                                                   |
| ---------------------------- | ------------------------------------------------------------------------------- |
| **Sandboxed execution**      | Every tool invocation runs in an ephemeral Docker or Bubblewrap sandbox — never unguarded on the host |
| **Multi-provider LLM**       | Gemini, OpenAI, Anthropic, OpenRouter, and OpenAI-compatible local/gateway endpoints via `LLMProvider` |
| **Production observability** | Structured JSON logs, `stream.jsonl` / `journal.jsonl` event streams, and token/cost tracking |
| **Queue-based scaling**      | In-memory or Redis task queue with per-run Git worktrees for concurrent agent runs |

---

## 2. Goals & Vision

### Core Goals

- Provide a **verified end-to-end coding harness** that modifies repositories in isolated sandboxes and checks candidate patches on an independent clean checkout.
- Implement **production-grade patterns**: retries, budgets, structured logging, durable journals, and cost tracking.
- Support **multiple LLM providers** behind a unified capability-aware abstraction.
- Keep the **core domain-agnostic** so domain specializations ship as external extensions (`plugins/`).

### Long-Term Vision

| Dimension          | Starting Point              | Evolution Path                                                    |
| ------------------ | --------------------------- | ----------------------------------------------------------------- |
| **Interface**      | CLI-first                   | → Hosted REST/SSE API → ACP IDE clients & Studio Web IDE          |
| **Isolation**      | Docker / Bubblewrap         | → Cloud multi-tenant control plane (`agent-forge-cloud`)          |
| **Agent topology** | Single agent, single task   | → Bounded subagents → Router–Worker Super-Agent & declarative `system.yaml` |
| **Tool ecosystem** | Built-in tools              | → Python entry-point plugins → External MCP servers               |
| **Memory**         | Stateless per-run           | → Durable `DevSession` snapshots & `.agent-forge/memory.md`       |

---

## 3. System Architecture

### 3.1 High-Level Diagram

```
┌───────────────────────────────────────────────────────────────────┐
│                          CLI / API / ACP                          │
│              (Click CLI + FastAPI /v1/runs + ACP stdio/WS)        │
└────────────────────────────┬──────────────────────────────────────┘
                             │
                             ▼
┌───────────────────────────────────────────────────────────────────┐
│                     Orchestration Layer                           │
│  ┌─────────────┐  ┌──────────────┐  ┌─────────────────────────┐   │
│  │ Task Queue  │  │ State Machine│  │ Event Bus / Stream      │   │
│  │ (Redis/Mem) │  │ (run state)  │  │ (pub/sub + JSONL/SSE)   │   │
│  └──────┬──────┘  └──────┬───────┘  └────────────┬────────────┘   │
└─────────┼────────────────┼───────────────────────┼────────────────┘
          │                │                       │
          ▼                ▼                       ▼
┌───────────────────────────────────────────────────────────────────┐
│                        Agent Core                                 │
│  ┌──────────────────────────────────────────────────────────────┐ │
│  │                ReAct / Code Mode Loop                        │ │
│  │  1. Observe → 2. Reason (LLM) → 3. Act (Tool) → 4. Verify    │ │
│  └──────────┬───────────────┬───────────────────────────────────┘ │
│             │               │                                     │
│             ▼               ▼                                     │
│  ┌──────────────┐  ┌───────────────┐                              │
│  │  LLM Client  │  │ Tool Registry │                              │
│  │  (adapters)  │  │ (built-in+MCP)│                              │
│  └──────┬───────┘  └───────┬───────┘                              │
└─────────┼──────────────────┼──────────────────────────────────────┘
          │                  │
          ▼                  ▼
┌──────────────────┐  ┌─────────────────────────────────────────────┐
│  LLM Providers   │  │          Sandbox Runtime (Docker / bwrap)   │
└──────────────────┘  └─────────────────────────────────────────────┘
```

### 3.2 Request Flow (Sequence)

```
User ──▶ CLI/API
           │
           ├─ 1. Create AgentRun (state=PENDING)
           ├─ 2. Enqueue task in Task Queue (or run directly)
           │
     Worker ──▶ Pick up task
           │
           ├─ 3. Transition state → RUNNING
           ├─ 4. Provision sandbox (Docker container or bwrap namespace)
           ├─ 5. Enter ReAct / Code Mode loop (ContextEngine + ApprovalGate)
           ├─ 6. Evaluate CompletionContract & optional clean-checkout verification
           ├─ 7. Transition state → COMPLETED | VERIFICATION_FAILED | FAILED | TIMEOUT
           └─ 8. Tear down sandbox + persist summary & journals
```

---

## 12. Roadmap

The [canonical roadmap](../roadmap.md) lists the current local and hosted milestones.
The [delivery plan](../delivery-plan.md) records their issue order and exit criteria.
