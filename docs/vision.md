# Agent Forge vision

Agent Forge is an **open, model-agnostic, self-hostable agent runtime** built on a small, measurable, domain-agnostic execution harness. Its results are independently verified and its policies are enforced.

A developer or team can run the same verified task on a laptop, in CI, or on any sandbox provider, with the model they choose. The CLI, any ACP-compatible IDE, Agent Forge Studio, and a public Python API drive that one runtime. It serves three uses: an agentic coding Studio, a framework for building agentic apps, and declarative multi-agent systems that teams can host. Coding is the verified domain today. A general task contract (an artifact plus a verify command) extends the same guarantees to other work.

Every run keeps four properties:

- **Verified:** Outputs are tied to a known base revision and pass independent checks before a run counts as complete.
- **Contained:** Sandboxed execution, default-deny egress allowlists, host-brokered secrets, and explicit approval policies.
- **Observable:** Durable run journals, live event streams, token and cost attribution, and published eval results.
- **Portable:** No dependency on one model vendor, one sandbox provider, or one hosting platform. Standard MCP, ACP, and Agent Skills interop.

Three capabilities are experimental and opt-in until live results support them: the **Super-Agent** orchestrator, subagent delegation, and declarative multi-agent systems (`system.yaml`). The hosted service and control plane are a reference deployment of the runtime.

The core (`agent_forge/*`) remains a compact, domain-agnostic harness checked mechanically for boundaries and measured by benchmarks. Extensions, Studio clients, and the reference control plane layer around that runtime without custom agent wire protocols.

The [strategy](strategy.md) explains how to deliver and measure this. [ADR-032](adr/032-evidence-gated-orchestration-and-core-package-boundary.md) records the current direction, [ADR-031](adr/031-multi-agent-cloud-platform-and-super-agent.md) records the multi-agent architecture, and the [roadmap](roadmap.md) tracks delivery milestones and issues.
