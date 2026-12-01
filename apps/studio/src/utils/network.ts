import type { NetworkStatus } from "../types/acp";

/** Read `_meta.agentForge.network` from a turn result; `null` means the network is off. */
export function parseNetwork(meta: { agentForge?: { network?: unknown } } | undefined): NetworkStatus | null {
  const raw = meta?.agentForge?.network;
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const r = raw as Record<string, unknown>;
  const mode = typeof r.mode === "string" ? r.mode : "off";
  if (mode === "off") {
    return null;
  }
  const strings = (value: unknown): string[] =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
  return {
    mode,
    hosts: strings(r.hosts),
    requests: typeof r.requests === "number" ? r.requests : 0,
    blocked: strings(r.blocked),
  };
}

const MODE_LABELS: Record<string, string> = {
  registries: "Package registries",
  allowlist: "Registries and chosen hosts",
  open: "Any public host",
  "legacy-open": "Open network (unproxied)",
};

/** Short label for a network mode, such as "Package registries". */
export function networkModeLabel(mode: string): string {
  return MODE_LABELS[mode] ?? mode;
}
