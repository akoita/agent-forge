import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TerminalPanel } from "../components/TerminalPanel";
import type { WebSocketLike } from "../services/acpClient";

class MockTermSocket implements WebSocketLike {
  readyState = 1;
  sent: string[] = [];
  private listeners = new Map<string, Array<(ev: Record<string, unknown>) => void>>();

  constructor(public readonly url: string) {}

  addEventListener(type: "open", listener: () => void): void;
  addEventListener(type: "message", listener: (ev: { data: unknown }) => void): void;
  addEventListener(
    type: "close",
    listener: (ev: { code?: number; reason?: string }) => void,
  ): void;
  addEventListener(type: "error", listener: () => void): void;
  addEventListener(type: string, listener: (ev: never) => void): void {
    const existing = this.listeners.get(type) ?? [];
    existing.push(listener as (ev: Record<string, unknown>) => void);
    this.listeners.set(type, existing);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {}

  emitClose(): void {
    for (const cb of this.listeners.get("close") ?? []) cb({ code: 1006 });
  }

  emitOpen(): void {
    for (const cb of this.listeners.get("open") ?? []) cb({});
  }

  emitJson(payload: Record<string, unknown>): void {
    for (const cb of this.listeners.get("message") ?? []) {
      cb({ data: JSON.stringify(payload) });
    }
  }
}

describe("TerminalPanel", () => {
  it("connects without URL tokens, sends resize frame on open, and handles exit events", () => {
    let sock: MockTermSocket | null = null;
    render(
      <TerminalPanel
        open
        connected
        wsUrl="ws://127.0.0.1:8765/ws/terminal"
        webSocketFactory={function TermFactory(url: string) {
          sock = new MockTermSocket(url);
          return sock;
        } as unknown as new (url: string) => WebSocketLike}
        onClose={() => {}}
      />,
    );

    expect(sock).not.toBeNull();
    act(() => {
      sock!.emitOpen();
    });
    // A working terminal does not announce that it works.
    expect(screen.queryByText("Connecting...")).not.toBeInTheDocument();
    expect(JSON.parse(sock!.sent[0])).toEqual({ type: "resize", cols: 80, rows: 24 });

    act(() => {
      sock!.emitJson({ type: "output", data: "hello\n" });
      sock!.emitJson({ type: "exit", code: 0 });
    });
    expect(screen.getByText("Exited (0)")).toBeInTheDocument();
  });

  it("signs in again and retries once when the bridge refuses the socket", async () => {
    const socks: MockTermSocket[] = [];
    const factory = function TermFactory(url: string) {
      socks.push(new MockTermSocket(url));
      return socks[socks.length - 1];
    } as unknown as new (url: string) => WebSocketLike;
    const onReauthenticate = vi.fn().mockResolvedValue("ok");
    render(
      <TerminalPanel
        open
        connected
        wsUrl="ws://127.0.0.1:8765/ws/terminal"
        webSocketFactory={factory}
        onClose={() => {}}
        onReauthenticate={onReauthenticate}
      />,
    );
    await act(async () => socks[0].emitClose());
    expect(onReauthenticate).toHaveBeenCalledTimes(1);
    expect(socks).toHaveLength(2);
    expect(screen.queryByRole("alert")).toBeNull();

    // Refused again: say so instead of looping, and leave Reconnect to the user.
    await act(async () => socks[1].emitClose());
    expect(onReauthenticate).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("alert")).toHaveTextContent("The terminal could not connect");
    await act(async () => screen.getByRole("button", { name: "Reconnect" }).click());
    expect(socks).toHaveLength(3);
  });

  it("rejects WebSocket URLs carrying query tokens", () => {
    render(
      <TerminalPanel
        open
        connected
        wsUrl="ws://127.0.0.1:8765/ws/terminal?token=bad"
        onClose={() => {}}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(/query parameters/i);
  });
});
