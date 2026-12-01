import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ProcessesTray } from "../components/ProcessesTray";
import type { BackgroundProcess, PreviewPort } from "../types/workspace";

const server: BackgroundProcess = {
  sessionId: "s1",
  processId: "t1",
  command: "npm run dev",
  running: true,
  exitCode: null,
  elapsedSeconds: 125,
};
const build: BackgroundProcess = {
  sessionId: "s1",
  processId: "t2",
  command: "npm run build -- --watch",
  running: false,
  exitCode: 1,
  elapsedSeconds: 9,
};
const port: PreviewPort = { sessionId: "s1", port: 5173, url: null };

function renderTray(overrides: Partial<Parameters<typeof ProcessesTray>[0]> = {}) {
  const props = {
    ports: [port],
    processes: [build, server],
    onClose: vi.fn(),
    onPreview: vi.fn(),
    onStopPort: vi.fn(async () => {}),
    onStopProcess: vi.fn(async () => {}),
    loadLog: vi.fn(async () => ({
      text: "VITE ready in 300 ms\n  Local: http://localhost:5173/\n",
      truncated: true,
      running: true,
      exitCode: null,
    })),
    ...overrides,
  };
  render(<ProcessesTray {...props} />);
  return props;
}

describe("ProcessesTray", () => {
  it("lists servers and background commands, running ones first", () => {
    renderTray();
    expect(screen.getByRole("list", { name: "Servers" })).toHaveTextContent("Port 5173");
    const commands = screen.getByRole("list", { name: "Background commands" });
    const rows = commands.querySelectorAll("li");
    expect(rows[0]).toHaveTextContent("npm run dev");
    expect(rows[0]).toHaveTextContent("2m");
    expect(rows[1]).toHaveTextContent("exit 1");
    // A finished command can be read but not stopped.
    expect(screen.queryByRole("button", { name: "Stop npm run build -- --watch" })).not.toBeInTheDocument();
  });

  it("shows the tail of a command's logs", async () => {
    const user = userEvent.setup();
    const props = renderTray();
    await user.click(screen.getByRole("button", { name: "Show logs of npm run dev" }));
    const log = await screen.findByLabelText("Logs of npm run dev");
    await waitFor(() => expect(log).toHaveTextContent("VITE ready in 300 ms"));
    expect(log).toHaveTextContent("earlier output omitted");
    expect(props.loadLog).toHaveBeenCalledWith(server);
    await user.click(screen.getByRole("button", { name: "Hide logs of npm run dev" }));
    expect(screen.queryByLabelText("Logs of npm run dev")).not.toBeInTheDocument();
  });

  it("stops a command, stops a server and opens a preview", async () => {
    const user = userEvent.setup();
    const props = renderTray();
    await user.click(screen.getByRole("button", { name: "Stop npm run dev" }));
    expect(props.onStopProcess).toHaveBeenCalledWith(server);
    await user.click(screen.getByRole("button", { name: "Stop the server on port 5173" }));
    expect(props.onStopPort).toHaveBeenCalledWith(port);
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(props.onPreview).toHaveBeenCalledWith(port);
  });

  it("closes with Escape and explains an empty tray", async () => {
    const user = userEvent.setup();
    const props = renderTray({ ports: [], processes: [] });
    expect(screen.getByText(/Nothing is running/)).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(props.onClose).toHaveBeenCalled();
  });
});
