import { describe, expect, it } from "vitest";
import { singleAgentSystem, SystemBuilder, validateSystemSpec } from "../sdk/systemSdk";

describe("systemSdk", () => {
  it("builds valid single-agent and multi-agent topologies", () => {
    const single = singleAgentSystem("solo-app", { verifyCommand: "pytest -q" });
    expect(validateSystemSpec(single).valid).toBe(true);
    expect(single.agents[0].id).toBe("coder");

    const multi = new SystemBuilder("platform-delivery")
      .addMemoryNamespace("team-repo")
      .addMcpServer("github", { transport: "http", url: "https://api.github.com/mcp" })
      .addAgent("router", "router", {
        entry: true,
        memory: { scope: "repo", namespace: "team-repo", read_only: true, max_entries: 100 },
      })
      .addAgent("worker-api", "worker", {
        memory: { scope: "repo", namespace: "team-repo", read_only: false, max_entries: 100 },
        tools: {
          builtin: ["read_file", "apply_patch"],
          mcp_servers: ["github"],
          extensions: [],
          allow_tools: [],
          deny_tools: [],
        },
        scope_globs: ["src/api/**"],
      })
      .addAgent("verifier", "verifier", { verify_command: "pytest -q" })
      .addEdge("router", "worker-api", { kind: "delegate" })
      .addEdge("worker-api", "verifier", { kind: "verify" })
      .build();

    const report = validateSystemSpec(multi);
    expect(report.valid).toBe(true);
    expect(report.topological_order).toEqual(["router", "worker-api", "verifier"]);
  });

  it("rejects cycles, unreachable nodes, missing bindings, and unsafe egress policies", () => {
    const invalid = new SystemBuilder("broken")
      .addAgent("a", "router", {
        entry: true,
        instructions: "Use key sk-1234567890abcdef1234567890abcdef",
        tools: {
          builtin: [],
          mcp_servers: ["missing-mcp"],
          extensions: [],
          allow_tools: [],
          deny_tools: [],
        },
        sandbox: {
          backend: "docker",
          image: "agent-forge-sandbox:latest",
          network_enabled: true,
          allowed_egress_domains: [],
          cpu_limit: 1,
          memory_limit: "512m",
          timeout_seconds: 300,
        },
        approvals: { mode: "auto", require_approval_for: [], escalate_to: null },
      })
      .addAgent("b", "worker", {
        memory: { scope: "shared", namespace: "undeclared-ns", read_only: false, max_entries: 50 },
      })
      .addAgent("orphan", "specialist")
      .addEdge("a", "b")
      .addEdge("b", "a")
      .build();

    const report = validateSystemSpec(invalid);
    expect(report.valid).toBe(false);
    const codes = new Set(report.issues.map((i) => i.code));
    expect(codes.has("TOPOLOGY_CYCLE")).toBe(true);
    expect(codes.has("UNREACHABLE_AGENT")).toBe(true);
    expect(codes.has("MISSING_MCP_BINDING")).toBe(true);
    expect(codes.has("MISSING_MEMORY_NAMESPACE")).toBe(true);
    expect(codes.has("HARDCODED_SECRET")).toBe(true);
    expect(codes.has("UNSAFE_EGRESS_APPROVAL")).toBe(true);
  });
});
