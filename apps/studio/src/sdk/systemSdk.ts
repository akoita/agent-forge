export const SYSTEM_API_VERSION = "agent-forge.io/v1alpha1" as const;

export type AgentRole = "router" | "worker" | "verifier" | "specialist";
export type EdgeKind = "handoff" | "delegate" | "verify" | "escalate";
export type TriggerKind = "cli" | "acp" | "webhook" | "github_event" | "schedule";
export type ApprovalMode = "auto" | "prompt" | "deny";

export interface SystemMetadata {
  name: string;
  version: string;
  description: string;
  owner: string;
  labels: Record<string, string>;
}

export interface ModelConfig {
  provider: string;
  model: string;
  temperature: number;
  reasoning_effort?: string | null;
  fallback_models: string[];
}

export interface MemoryBinding {
  scope: "none" | "session" | "repo" | "shared";
  namespace: string;
  read_only: boolean;
  max_entries: number;
}

export interface ToolBindings {
  builtin: string[];
  mcp_servers: string[];
  extensions: string[];
  allow_tools: string[];
  deny_tools: string[];
}

export interface SandboxPolicy {
  backend: "docker" | "bwrap";
  image: string;
  network_enabled: boolean;
  allowed_egress_domains: string[];
  cpu_limit: number;
  memory_limit: string;
  timeout_seconds: number;
}

export interface SecretRef {
  name: string;
  env_var: string;
  required: boolean;
  scope: "host_only" | "mcp_auth";
}

export interface ApprovalPolicy {
  mode: ApprovalMode;
  require_approval_for: string[];
  escalate_to?: string | null;
}

export interface AgentBudget {
  max_iterations: number;
  max_tokens: number;
  max_cost_usd?: number | null;
  max_duration_seconds?: number | null;
}

export interface SystemBudget {
  max_total_tokens: number;
  max_total_cost_usd?: number | null;
  max_concurrent_agents: number;
  max_wall_clock_seconds: number;
}

export interface AgentSpec {
  id: string;
  role: AgentRole;
  description: string;
  instructions: string;
  profile_id?: string | null;
  model: ModelConfig;
  memory: MemoryBinding;
  tools: ToolBindings;
  sandbox: SandboxPolicy;
  secrets: SecretRef[];
  approvals: ApprovalPolicy;
  budget: AgentBudget;
  scope_globs: string[];
  verify_command: string;
}

export interface EdgeSpec {
  source: string;
  target: string;
  kind: EdgeKind;
  condition: string;
  max_hops: number;
}

export interface TriggerSpec {
  id: string;
  kind: TriggerKind;
  entry_agent: string;
  enabled: boolean;
  schedule_cron: string;
  events: string[];
  webhook_path: string;
  secret_ref?: string | null;
}

export interface EvalContractSpec {
  verify_command: string;
  min_verified_rate: number;
  max_human_interrupts: number;
  require_clean_worktrees: boolean;
}

export interface MultiAgentSystemSpec {
  api_version: typeof SYSTEM_API_VERSION;
  kind: "AgentSystem";
  metadata: SystemMetadata;
  entry_agent: string;
  agents: AgentSpec[];
  edges: EdgeSpec[];
  triggers: TriggerSpec[];
  mcp_servers: Record<string, Record<string, unknown>>;
  memory_namespaces: string[];
  budgets: SystemBudget;
  eval_contract: EvalContractSpec;
}

export interface ValidationIssue {
  code: string;
  level: "error" | "warning";
  path: string;
  message: string;
}

export interface ValidationReport {
  valid: boolean;
  issues: ValidationIssue[];
  topological_order: string[];
  reachable_agents: string[];
}

const SECRET_PATTERNS: RegExp[] = [
  /AIza[0-9A-Za-z_-]{20,}/,
  /sk-[A-Za-z0-9_-]{20,}/,
  /ghp_[A-Za-z0-9]{20,}/,
  /AKIA[0-9A-Z]{16}/,
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/,
];

function hasSecretLiteral(text: string): boolean {
  return SECRET_PATTERNS.some((pattern) => pattern.test(text));
}

export class SystemBuilder {
  private readonly metadata: SystemMetadata;
  private entryAgent = "";
  private readonly agents: AgentSpec[] = [];
  private readonly edges: EdgeSpec[] = [];
  private readonly triggers: TriggerSpec[] = [];
  private readonly mcpServers: Record<string, Record<string, unknown>> = {};
  private readonly memoryNamespaces: string[] = ["default"];
  private budgets: SystemBudget = {
    max_total_tokens: 400_000,
    max_total_cost_usd: null,
    max_concurrent_agents: 4,
    max_wall_clock_seconds: 900,
  };
  private evalContract: EvalContractSpec = {
    verify_command: "",
    min_verified_rate: 1.0,
    max_human_interrupts: 3,
    require_clean_worktrees: true,
  };

  constructor(name: string, options?: Partial<Omit<SystemMetadata, "name">>) {
    this.metadata = {
      name,
      version: options?.version ?? "0.1.0",
      description: options?.description ?? "",
      owner: options?.owner ?? "",
      labels: options?.labels ?? {},
    };
  }

  addMemoryNamespace(namespace: string): this {
    if (!this.memoryNamespaces.includes(namespace)) {
      this.memoryNamespaces.push(namespace);
    }
    return this;
  }

  addMcpServer(name: string, config: Record<string, unknown>): this {
    this.mcpServers[name] = { ...config };
    return this;
  }

  setBudgets(budgets: Partial<SystemBudget>): this {
    this.budgets = { ...this.budgets, ...budgets };
    return this;
  }

  setEvalContract(contract: Partial<EvalContractSpec>): this {
    this.evalContract = { ...this.evalContract, ...contract };
    return this;
  }

  setEntryAgent(agentId: string): this {
    this.entryAgent = agentId;
    return this;
  }

  addAgent(
    id: string,
    role: AgentRole,
    options?: Partial<Omit<AgentSpec, "id" | "role">> & { entry?: boolean },
  ): this {
    const spec: AgentSpec = {
      id,
      role,
      description: options?.description ?? "",
      instructions: options?.instructions ?? "",
      profile_id: options?.profile_id ?? null,
      model: options?.model ?? {
        provider: "gemini",
        model: "gemini-4-hydrogen",
        temperature: 0.0,
        fallback_models: [],
      },
      memory: options?.memory ?? {
        scope: "repo",
        namespace: "default",
        read_only: false,
        max_entries: 200,
      },
      tools: options?.tools ?? {
        builtin: [],
        mcp_servers: [],
        extensions: [],
        allow_tools: [],
        deny_tools: [],
      },
      sandbox: options?.sandbox ?? {
        backend: "docker",
        image: "agent-forge-sandbox:latest",
        network_enabled: false,
        allowed_egress_domains: [],
        cpu_limit: 1.0,
        memory_limit: "512m",
        timeout_seconds: 300,
      },
      secrets: options?.secrets ?? [],
      approvals: options?.approvals ?? {
        mode: "prompt",
        require_approval_for: [],
        escalate_to: null,
      },
      budget: options?.budget ?? {
        max_iterations: 12,
        max_tokens: 80_000,
        max_cost_usd: null,
        max_duration_seconds: null,
      },
      scope_globs: options?.scope_globs ?? [],
      verify_command: options?.verify_command ?? "",
    };
    this.agents.push(spec);
    if (options?.entry || !this.entryAgent) {
      this.entryAgent = id;
    }
    return this;
  }

  addEdge(
    source: string,
    target: string,
    options?: Partial<Omit<EdgeSpec, "source" | "target">>,
  ): this {
    this.edges.push({
      source,
      target,
      kind: options?.kind ?? "handoff",
      condition: options?.condition ?? "",
      max_hops: options?.max_hops ?? 3,
    });
    return this;
  }

  addTrigger(
    id: string,
    kind: TriggerKind,
    options?: Partial<Omit<TriggerSpec, "id" | "kind">>,
  ): this {
    this.triggers.push({
      id,
      kind,
      entry_agent: options?.entry_agent ?? this.entryAgent,
      enabled: options?.enabled ?? true,
      schedule_cron: options?.schedule_cron ?? "",
      events: options?.events ?? [],
      webhook_path: options?.webhook_path ?? "",
      secret_ref: options?.secret_ref ?? null,
    });
    return this;
  }

  build(): MultiAgentSystemSpec {
    return {
      api_version: SYSTEM_API_VERSION,
      kind: "AgentSystem",
      metadata: this.metadata,
      entry_agent: this.entryAgent,
      agents: [...this.agents],
      edges: [...this.edges],
      triggers: [...this.triggers],
      mcp_servers: { ...this.mcpServers },
      memory_namespaces: [...this.memoryNamespaces],
      budgets: { ...this.budgets },
      eval_contract: { ...this.evalContract },
    };
  }

  validate(): ValidationReport {
    return validateSystemSpec(this.build());
  }
}

export function singleAgentSystem(
  name: string,
  options?: {
    provider?: string;
    model?: string;
    approvalMode?: ApprovalMode;
    verifyCommand?: string;
    instructions?: string;
  },
): MultiAgentSystemSpec {
  return new SystemBuilder(name, { description: `Single-agent system for ${name}` })
    .addAgent("coder", "worker", {
      entry: true,
      instructions:
        options?.instructions ?? "Complete bounded repository changes and verify locally.",
      model: {
        provider: options?.provider ?? "gemini",
        model: options?.model ?? "gemini-4-hydrogen",
        temperature: 0.0,
        fallback_models: [],
      },
      approvals: {
        mode: options?.approvalMode ?? "prompt",
        require_approval_for: [],
        escalate_to: null,
      },
      scope_globs: ["**"],
      verify_command: options?.verifyCommand ?? "",
    })
    .addTrigger("cli", "cli", { entry_agent: "coder" })
    .addTrigger("acp", "acp", { entry_agent: "coder" })
    .setEvalContract({ verify_command: options?.verifyCommand ?? "" })
    .build();
}

export function validateSystemSpec(spec: MultiAgentSystemSpec): ValidationReport {
  const issues: ValidationIssue[] = [];
  const agentsById = new Map<string, AgentSpec>();
  for (const [idx, agent] of spec.agents.entries()) {
    if (agentsById.has(agent.id)) {
      issues.push({
        code: "DUPLICATE_AGENT_ID",
        level: "error",
        path: `agents[${idx}].id`,
        message: `Duplicate agent id '${agent.id}'.`,
      });
    } else {
      agentsById.set(agent.id, agent);
    }
  }

  if (!agentsById.has(spec.entry_agent)) {
    issues.push({
      code: "UNKNOWN_ENTRY_AGENT",
      level: "error",
      path: "entry_agent",
      message: `entry_agent '${spec.entry_agent}' is not defined.`,
    });
  }

  const inDegree = new Map<string, number>();
  const adjDag = new Map<string, string[]>();
  const adjReach = new Map<string, string[]>();
  for (const aid of agentsById.keys()) {
    inDegree.set(aid, 0);
    adjDag.set(aid, []);
    adjReach.set(aid, []);
  }

  for (const [idx, edge] of spec.edges.entries()) {
    if (edge.source === edge.target) {
      issues.push({
        code: "SELF_LOOP_EDGE",
        level: "error",
        path: `edges[${idx}]`,
        message: `Self-loop edge on '${edge.source}'.`,
      });
    }
    if (!agentsById.has(edge.source) || !agentsById.has(edge.target)) {
      issues.push({
        code: "UNKNOWN_EDGE_REF",
        level: "error",
        path: `edges[${idx}]`,
        message: `Edge '${edge.source} -> ${edge.target}' references unknown agent.`,
      });
      continue;
    }
    adjReach.get(edge.source)?.push(edge.target);
    if (edge.kind !== "escalate" && edge.source !== edge.target) {
      adjDag.get(edge.source)?.push(edge.target);
      inDegree.set(edge.target, (inDegree.get(edge.target) ?? 0) + 1);
    }
  }

  const queue = Array.from(inDegree.entries())
    .filter(([, deg]) => deg === 0)
    .map(([aid]) => aid);
  const topo: string[] = [];
  while (queue.length > 0) {
    const curr = queue.shift() as string;
    topo.push(curr);
    for (const nxt of adjDag.get(curr) ?? []) {
      const nextDeg = (inDegree.get(nxt) ?? 0) - 1;
      inDegree.set(nxt, nextDeg);
      if (nextDeg === 0) {
        queue.push(nxt);
      }
    }
  }
  if (topo.length !== agentsById.size) {
    issues.push({
      code: "TOPOLOGY_CYCLE",
      level: "error",
      path: "edges",
      message: "Agent graph contains a directed cycle.",
    });
  }

  const reachable = new Set<string>();
  const bfs: string[] = [];
  if (agentsById.has(spec.entry_agent)) {
    bfs.push(spec.entry_agent);
  }
  for (const trig of spec.triggers) {
    if (trig.enabled && agentsById.has(trig.entry_agent)) {
      bfs.push(trig.entry_agent);
    }
  }
  while (bfs.length > 0) {
    const node = bfs.shift() as string;
    if (reachable.has(node)) {
      continue;
    }
    reachable.add(node);
    for (const nxt of adjReach.get(node) ?? []) {
      bfs.push(nxt);
    }
  }
  for (const aid of agentsById.keys()) {
    if (!reachable.has(aid)) {
      issues.push({
        code: "UNREACHABLE_AGENT",
        level: "error",
        path: `agents.${aid}`,
        message: `Agent '${aid}' is unreachable from entry_agent and triggers.`,
      });
    }
  }

  const namespaces = new Set(spec.memory_namespaces);
  const mcpNames = new Set(Object.keys(spec.mcp_servers));
  for (const [idx, agent] of spec.agents.entries()) {
    if (agent.memory.scope !== "none" && !namespaces.has(agent.memory.namespace)) {
      issues.push({
        code: "MISSING_MEMORY_NAMESPACE",
        level: "error",
        path: `agents[${idx}].memory.namespace`,
        message: `Undeclared memory namespace '${agent.memory.namespace}'.`,
      });
    }
    for (const srv of agent.tools.mcp_servers) {
      if (!mcpNames.has(srv)) {
        issues.push({
          code: "MISSING_MCP_BINDING",
          level: "error",
          path: `agents[${idx}].tools.mcp_servers`,
          message: `Undeclared MCP server '${srv}'.`,
        });
      }
    }
    if (hasSecretLiteral(agent.instructions)) {
      issues.push({
        code: "HARDCODED_SECRET",
        level: "error",
        path: `agents[${idx}].instructions`,
        message: `Hardcoded credential detected in agent '${agent.id}' instructions.`,
      });
    }
    if (
      agent.sandbox.network_enabled &&
      agent.sandbox.allowed_egress_domains.length === 0 &&
      agent.approvals.mode === "auto"
    ) {
      issues.push({
        code: "UNSAFE_EGRESS_APPROVAL",
        level: "error",
        path: `agents[${idx}]`,
        message: `Unrestricted egress with auto approvals on agent '${agent.id}'.`,
      });
    }
  }

  const valid = issues.every((item) => item.level !== "error");
  return {
    valid,
    issues,
    topological_order: valid ? topo : [],
    reachable_agents: Array.from(reachable),
  };
}

export function serializeSystemJson(spec: MultiAgentSystemSpec): string {
  return JSON.stringify(spec, null, 2);
}
