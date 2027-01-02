import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { StudioApp } from "../App";
import type { ACPTransport, SessionConfigOption } from "../types/acp";
import type { ProviderKeyStatus, WorkspaceTransport } from "../types/workspace";

const FAKE_KEY = `fake-${"x".repeat(20)}WXYZ`;

function providerOption(value: string): SessionConfigOption {
  return {
    id: "provider",
    name: "Provider",
    type: "select",
    currentValue: value,
    options: [
      { value: "anthropic", name: "anthropic" },
      { value: "openai", name: "openai" },
    ],
  };
}

function fakeAcp(): ACPTransport {
  return {
    connect: vi.fn(async () => {}),
    disconnect: vi.fn(),
    getConnectionState: () => "connected",
    initialize: vi.fn(async () => ({ protocolVersion: 1, agentCapabilities: { loadSession: true } })),
    listSessions: vi.fn(async () => ({ sessions: [] })),
    newSession: vi.fn(async () => ({ sessionId: "sess_keys", configOptions: [providerOption("anthropic")] })),
    loadSession: vi.fn(async () => ({ configOptions: [providerOption("anthropic")] })),
    sendPrompt: vi.fn(async () => ({ stopReason: "end_turn" as const })),
    cancelSession: vi.fn(),
    setConfigOption: vi.fn(async () => ({ configOptions: [providerOption("anthropic")] })),
    setMode: vi.fn(async () => {}),
    respondToPermission: vi.fn(),
    onSessionUpdate: () => () => {},
    onPermissionRequest: () => () => {},
    onConnectionChange: () => () => {},
    setReadFileHandler: vi.fn(),
  } as unknown as ACPTransport;
}

function fakeWorkspace(): WorkspaceTransport & { saved: Map<string, string> } {
  const saved = new Map<string, string>();
  const status = (provider: string, envVar: string): ProviderKeyStatus => {
    const key = saved.get(provider);
    return {
      provider,
      envVar,
      source: key ? "stored" : null,
      last4: key ? key.slice(-4) : null,
      hasStoredKey: Boolean(key),
      storedLast4: key ? key.slice(-4) : null,
      canTest: true,
      keyUrl: `https://keys.example/${provider}`,
      keyNote: "A free one works.",
    };
  };
  const all = () => [status("anthropic", "ANTHROPIC_API_KEY"), status("openai", "OPENAI_API_KEY")];
  return {
    saved,
    connectWithToken: vi.fn(async () => {}),
    logout: vi.fn(async () => {}),
    getWorkspaceRoot: () => "/tmp/repo",
    listTree: vi.fn(async () => []),
    readFile: vi.fn(async (path: string) => ({ path, content: "", size: 0, mtime_ns: 1, encoding: "utf-8" })),
    writeFile: vi.fn(async (path: string) => ({ path, size: 0, mtime_ns: 1 })),
    getGitStatus: vi.fn(async () => ({ branch: "main", entries: [] })),
    getGitDiff: vi.fn(async () => ({ diff: "", truncated: false })),
    listProviderKeys: vi.fn(async () => ({ providers: all(), storePath: "/home/me/.agent-forge/credentials.json" })),
    saveProviderKey: vi.fn(async (provider: string, key: string) => {
      saved.set(provider, key);
      return {
        status: all().find((p) => p.provider === provider)!,
        check: { ok: true, message: `${provider} accepted the key.` },
      };
    }),
    testProviderKey: vi.fn(async (provider: string) => ({
      status: all().find((p) => p.provider === provider)!,
      check: { ok: true, message: `${provider} accepted the key.` },
    })),
    removeProviderKey: vi.fn(async (provider: string) => {
      saved.delete(provider);
      return { status: all().find((p) => p.provider === provider)!, check: null };
    }),
  };
}

describe("API keys", () => {
  it("offers Add key in the prompt box, saves through the bridge, and never shows the key", async () => {
    const user = userEvent.setup();
    const workspace = fakeWorkspace();
    render(<StudioApp transport={workspace} acpTransport={fakeAcp()} />);

    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    const notice = await screen.findByText(/Anthropic needs an API key/);
    await user.click(within(notice.closest(".composer-key-notice") as HTMLElement).getByRole("button", { name: "Add key" }));

    const dialog = await screen.findByRole("dialog", { name: "API keys" });
    const input = within(dialog).getByLabelText("Anthropic API key");
    expect(input).toHaveAttribute("type", "password");
    await waitFor(() => expect(input).toHaveFocus());
    await user.type(input, FAKE_KEY);
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(workspace.saveProviderKey).toHaveBeenCalledWith("anthropic", FAKE_KEY);
    await within(dialog).findByText("Saved. anthropic accepted the key.");
    expect(within(dialog).getByText("Saved key, ends WXYZ.")).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toContain(FAKE_KEY);
    expect(screen.queryByText(/Anthropic needs an API key/)).not.toBeInTheDocument();

    const anthropicRow = dialog.querySelector('[data-provider="anthropic"]') as HTMLElement;
    await user.click(within(anthropicRow).getByRole("button", { name: "Test" }));
    expect(workspace.testProviderKey).toHaveBeenCalledWith("anthropic");

    await user.click(within(anthropicRow).getByRole("button", { name: "Remove" }));
    expect(workspace.removeProviderKey).toHaveBeenCalledWith("anthropic");
    const getKey = await within(anthropicRow).findByRole("link", { name: /Get a key/ });
    expect(getKey).toHaveAttribute("href", "https://keys.example/anthropic");
    expect(anthropicRow).toHaveTextContent("A free one works.");

    await user.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog", { name: "API keys" })).not.toBeInTheDocument();
    expect(await screen.findByText(/Anthropic needs an API key/)).toBeInTheDocument();
  });
});
