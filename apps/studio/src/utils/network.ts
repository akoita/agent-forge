import type { NetworkStatus } from "../types/acp";

/** Read `_meta.agentForge.network` from a turn result; `null` means the network is off. */
export function parseNetwork(
  meta: { agentForge?: { network?: unknown; autoGrants?: unknown } } | undefined,
): NetworkStatus | null {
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
  const status: NetworkStatus = {
    mode,
    hosts: strings(r.hosts),
    requests: typeof r.requests === "number" ? r.requests : 0,
    blocked: strings(r.blocked),
  };
  const grantedBy = networkGrantNote(meta?.agentForge?.autoGrants);
  if (grantedBy) {
    status.grantedBy = grantedBy;
  }
  return status;
}

/** "Auto allows package registries (versions pinned by uv.lock)" for the last network grant. */
function networkGrantNote(raw: unknown): string {
  if (!Array.isArray(raw)) {
    return "";
  }
  for (let i = raw.length - 1; i >= 0; i -= 1) {
    const grant = raw[i] as Record<string, unknown> | null;
    const category = typeof grant?.category === "string" ? grant.category : "";
    if (!category.startsWith("sandbox_network_") || category === "sandbox_network_off") {
      continue;
    }
    const rule = typeof grant?.rule === "string" ? grant.rule : "";
    const note = typeof grant?.note === "string" ? grant.note : "";
    return note ? `${rule} (${note})` : rule;
  }
  return "";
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
