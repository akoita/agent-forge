import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApprovalDialog } from "../components/ApprovalDialog";
import { NetworkStatusLine } from "../components/NetworkStatusLine";
import type { PermissionRequest } from "../types/acp";
import { parseNetwork } from "../utils/network";

const request = (mode: string, options = ["allow_once", "allow_always", "reject_once"]): PermissionRequest => ({
  requestId: 3,
  sessionId: "s",
  toolCall: {
    title: "request_sandbox_permission",
    kind: "other",
    rawInput: { mode, reason: "SQLAlchemy is missing, so the app cannot start.", hosts: ["api.github.com"] },
  },
  options: options.map((id) => ({ optionId: id, name: id, kind: id as "allow_once" })),
  policy: {
    category: `sandbox_network_${mode}`,
    reason: "",
    rule: "tool 'request_sandbox_permission' declares requires_approval",
    mode: "prompt",
  },
});

describe("network permission card", () => {
  it("says what opens and why, in words, with session-level wording", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    render(<ApprovalDialog request={request("registries")} onRespond={onRespond} />);
    const card = screen.getByRole("dialog", { name: "Network permission request" });
    expect(card).toHaveTextContent("Allow package downloads?");
    expect(card).toHaveTextContent("SQLAlchemy is missing");
    expect(card).toHaveTextContent("Package registries only");
    expect(card).not.toHaveTextContent("request_sandbox_permission declares");
    await user.click(screen.getByRole("button", { name: "Allow for this session" }));
    expect(onRespond).toHaveBeenCalledWith(3, "allow_always");
    expect(screen.getByRole("button", { name: "Not now" })).toBeInTheDocument();
  });

  it("names the hosts and warns for wider modes", () => {
    const { rerender } = render(
      <ApprovalDialog request={request("allowlist", ["allow_once", "reject_once"])} onRespond={vi.fn()} />,
    );
    expect(screen.getByRole("dialog")).toHaveTextContent("api.github.com, plus package registries");
    expect(screen.queryByRole("button", { name: "Allow for this session" })).toBeNull();
    rerender(<ApprovalDialog request={request("open", ["allow_once", "reject_once"])} onRespond={vi.fn()} />);
    expect(screen.getByRole("dialog")).toHaveTextContent("Any public host. Your local network and cloud metadata");
  });
});

describe("network status line", () => {
  it("is absent when off and reports an open network", async () => {
    expect(parseNetwork({ agentForge: {} })).toBeNull();
    expect(parseNetwork({ agentForge: { network: { mode: "off" } } })).toBeNull();
    const status = parseNetwork({
      agentForge: {
        network: { mode: "registries", hosts: ["pypi.org", "files.pythonhosted.org"], requests: 21, blocked: ["github.com"] },
      },
    });
    expect(status).not.toBeNull();
    const user = userEvent.setup();
    const onTurnOff = vi.fn();
    render(<NetworkStatusLine network={status!} onTurnOff={onTurnOff} />);
    const line = screen.getByRole("status", { name: "Sandbox network" });
    expect(line).toHaveTextContent("Network: Package registries");
    expect(line).toHaveTextContent("pypi.org, files.pythonhosted.org");
    expect(line).toHaveTextContent("21 requests · 1 blocked");
    await user.click(screen.getByRole("button", { name: "Turn off" }));
    expect(onTurnOff).toHaveBeenCalled();
  });

  it("says when an access-level rule opened the network without asking", () => {
    const status = parseNetwork({
      agentForge: {
        network: { mode: "registries", hosts: ["pypi.org"], requests: 2, blocked: [] },
        autoGrants: [
          { category: "sandbox_network_registries", rule: "Auto allows package registries", note: "versions pinned by uv.lock" },
        ],
      },
    });
    render(<NetworkStatusLine network={status!} />);
    const note = screen.getByText("Allowed without asking");
    expect(note).toHaveAttribute("title", "Auto allows package registries (versions pinned by uv.lock)");
  });
});
