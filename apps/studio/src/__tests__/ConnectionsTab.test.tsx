import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConnectionsTab } from "../components/ConnectionsTab";
import type {
  AvailableConnection,
  ConnectionDetails,
  ConnectionResult,
  ConnectionsApi,
  ConnectionSummary,
  ConnectionToolInfo,
} from "../types/workspace";

const GITHUB: AvailableConnection = {
  name: "github",
  title: "GitHub",
  where: "https://api.githubcopilot.com/mcp/",
  kind: "web",
  readCommands: [],
  auth: "token",
  catalog: true,
  tokenHelp: "Create a token at https://github.com/settings/tokens/new for your repositories.",
  summary: "Issues and pull requests.",
  website: "https://github.com",
  tokenFrom: "",
};

function tool(name: string, rule: ConnectionToolInfo["rule"], extra: Partial<ConnectionToolInfo> = {}): ConnectionToolInfo {
  return { name, description: name, rule, reason: "", digest: `d-${name}`, needsReview: false, suggestedRead: false, ...extra };
}

function details(summary: ConnectionSummary, tools: ConnectionToolInfo[], extra: Partial<ConnectionDetails> = {}): ConnectionDetails {
  return { ...summary, error: "", problem: "", limits: {}, tools, ...extra };
}

const NOTES: ConnectionSummary = {
  name: "notes",
  title: "notes",
  where: "npx -y notes-mcp@1.2.0",
  kind: "server",
  readCommands: [],
  auth: "none",
  catalog: false,
  tokenHelp: "",
};
const NEW_TOOLS = [
  tool("find", "off", { needsReview: true, suggestedRead: true }),
  tool("add", "off", { needsReview: true, description: "Adds\u202e a note" }),
];

function fakeApi(saved: ConnectionSummary[] = [], available: AvailableConnection[] = [GITHUB]) {
  const connections = [...saved];
  const settle = (found: ConnectionDetails): ConnectionResult => {
    if (!connections.some((item) => item.name === found.name)) connections.push(found);
    return { connection: found };
  };
  const api = {
    list: vi.fn(async () => ({
      connections: [...connections],
      available: available.filter((item) => !connections.some((c) => c.name === item.name)),
    })),
    add: vi.fn(async (body): Promise<ConnectionResult> =>
      body.catalog
        ? settle(
            details(GITHUB, [tool("issue_read", "read"), tool("issue_write", "change"), tool("fork", "off")], {
              limits: { owner: "octo", repo: "app" },
            }),
          )
        : settle(details({ ...NOTES, name: body.name ?? "" }, NEW_TOOLS)),
    ),
    signIn: vi.fn(async (): Promise<ConnectionResult> => ({})),
    finishSignIn: vi.fn(async (): Promise<ConnectionResult> => ({})),
    cancelSignIn: vi.fn(async (): Promise<ConnectionResult> => ({})),
    test: vi.fn(async (): Promise<ConnectionResult> => ({ connection: details(NOTES, NEW_TOOLS) })),
    review: vi.fn(async (_name: string, _seen: Record<string, string>, _reads: string[]): Promise<ConnectionResult> => ({
      connection: details(NOTES, [tool("find", "read"), tool("add", "change")]),
    })),
    signOut: vi.fn(async (): Promise<ConnectionResult> => ({})),
    remove: vi.fn(async (name: string): Promise<ConnectionResult> => {
      connections.splice(connections.findIndex((item) => item.name === name), 1);
      return {};
    }),
  } satisfies ConnectionsApi;
  return api;
}

afterEach(() => vi.restoreAllMocks());

describe("connections tab", () => {
  it("connects a catalog service with a pasted token and says what runs and what asks", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<ConnectionsTab api={api} connected />);
    await user.click(await screen.findByRole("button", { name: "Connect GitHub" }));
    expect(screen.getByRole("link", { name: "github.com/settings/tokens/new" })).toHaveAttribute(
      "href",
      "https://github.com/settings/tokens/new",
    );
    const box = screen.getByLabelText("Token for GitHub");
    expect(box).toHaveAttribute("type", "password");
    await user.type(box, "tok-1");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(api.add).toHaveBeenCalledWith({ catalog: "github", token: "tok-1" });
    expect(await screen.findByText("Limited to owner octo, repo app")).toBeInTheDocument();
    expect(screen.getByText("issue_write").closest("details")).toHaveTextContent("Asks you each time");
    expect(screen.queryByText("fork")).toBeNull();
    expect(document.body.innerHTML).not.toContain("tok-1");
  });

  it("uses a token already on the computer in one click, or another one", async () => {
    const user = userEvent.setup();
    const api = fakeApi([], [{ ...GITHUB, tokenFrom: "env:GITHUB_TOKEN" }]);
    render(<ConnectionsTab api={api} connected />);
    await user.click(await screen.findByRole("button", { name: "Use another" }));
    expect(screen.getByLabelText("Token for GitHub")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Connect GitHub" }));
    expect(api.add).toHaveBeenCalledWith({ catalog: "github" });
  });

  it("shows a program's exact command first, then asks which tools may run freely", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<ConnectionsTab api={api} connected />);
    await user.click(await screen.findByRole("button", { name: "Connect something else" }));
    await user.click(screen.getByRole("button", { name: "Local" }));
    await user.type(screen.getByLabelText("Name"), "Notes");
    await user.type(screen.getByLabelText("Command"), "npx -y notes-mcp@1.2.0");
    await user.type(screen.getByLabelText("Fixed values, one per line"), "team=OPS");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(api.add).not.toHaveBeenCalled();
    expect(screen.getByRole("group", { name: "Confirm the program" })).toHaveTextContent("npx -y notes-mcp@1.2.0");
    await user.click(screen.getByRole("button", { name: "Start and connect" }));
    expect(api.add).toHaveBeenCalledWith({
      name: "notes",
      command: "npx -y notes-mcp@1.2.0",
      auth: "none",
      limits: { team: "OPS" },
    });

    expect(await screen.findByRole("checkbox", { name: "find" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "add" })).not.toBeChecked();
    expect(screen.getByText("Adds\\u202e a note")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save choices" }));
    expect(api.review).toHaveBeenCalledWith("notes", { find: "d-find", add: "d-add" }, ["find"]);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save choices" })).toBeNull());
  });

  it("connects a command-line tool with the commands that run freely, and edits them later", async () => {
    const user = userEvent.setup();
    const gh: ConnectionSummary = { ...NOTES, name: "gh", title: "gh", where: "/usr/bin/gh", kind: "program" };
    const saved = { ...gh, readCommands: ["issue list"] };
    const api = fakeApi([], []);
    api.add.mockResolvedValue({ connection: details(saved, [tool("issue list ...", "read"), tool("every other command", "change")]) });
    render(<ConnectionsTab api={api} connected />);
    await user.click(await screen.findByRole("button", { name: "Connect something else" }));
    await user.click(screen.getByRole("button", { name: "Command" }));
    await user.type(screen.getByLabelText("Name"), "gh");
    await user.type(screen.getByLabelText("Program"), "gh");
    await user.type(screen.getByLabelText(/Commands that run without asking/), "issue list{Enter}");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByRole("group", { name: "Confirm the program" })).toHaveTextContent("with your account");
    api.list.mockResolvedValue({ connections: [saved], available: [] });
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(api.add).toHaveBeenCalledWith({ name: "gh", program: "gh", readCommands: ["issue list"], auth: "none" });

    expect(await screen.findByText("every other command")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Edit" }));
    const box = screen.getByLabelText(/Commands that run without asking/);
    expect(box).toHaveValue("issue list");
    await user.type(box, "{Enter}pr view");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(api.review).toHaveBeenCalledWith("gh", {}, ["issue list", "pr view"]);
  });

  it("opens the sign-in page, waits, and can give up", async () => {
    const user = userEvent.setup();
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    const api = fakeApi();
    let stop: (err: Error) => void = () => undefined;
    api.add.mockResolvedValue({ signInUrl: "https://as.example/authorize" });
    api.finishSignIn.mockReturnValue(new Promise((_resolve, reject) => (stop = reject)));
    api.cancelSignIn.mockImplementation(async () => {
      stop(new Error("The sign-in was cancelled."));
      return {};
    });
    render(<ConnectionsTab api={api} connected />);
    await user.click(await screen.findByRole("button", { name: "Connect something else" }));
    await user.type(screen.getByLabelText("Name"), "tracker");
    await user.type(screen.getByLabelText("Address"), "https://mcp.example.com/mcp");
    await user.selectOptions(screen.getByLabelText("Sign-in"), "oauth");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Finish signing in");
    expect(open).toHaveBeenCalledWith("https://as.example/authorize", "_blank", "noopener,noreferrer");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The sign-in was cancelled.");
  });

  it("asks before removing, and reports a failed check on its card", async () => {
    const user = userEvent.setup();
    const api = fakeApi([NOTES], []);
    api.test.mockResolvedValueOnce({ connection: details(NOTES, [], { error: "Could not start npx" }) });
    render(<ConnectionsTab api={api} connected />);
    await user.click(await screen.findByRole("button", { name: "Check notes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not start npx");
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(api.remove).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(screen.queryByText("notes")).toBeNull());
    expect(api.remove).toHaveBeenCalledWith("notes");
  });

  it("signs out of a saved GitHub sign-in that no connection uses", async () => {
    const api = fakeApi([], [{ ...GITHUB, tokenFrom: "store" }]);
    render(<ConnectionsTab api={api} connected />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(api.signOut).toHaveBeenCalledWith("github");
  });
});
