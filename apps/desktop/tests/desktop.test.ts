import { describe, expect, it, vi } from "vitest";
import { parseReadyLine, StudioBridge } from "../src/bridge.js";
import { commandFromSettings, defaultCommand } from "../src/command.js";
import { isWebLink, linkLimiter, mayUsePermission } from "../src/policy.js";

const READY = { event: "agent-forge-studio-ready", connect_url: "http://127.0.0.1:4100/#token=t" };
const node = (script: string) => ({ file: process.execPath, args: ["-e", script] });

describe("launch command", () => {
  it("runs through WSL on Windows and the login shell elsewhere", () => {
    expect(defaultCommand("win32", {}).file).toBe("wsl.exe");
    expect(defaultCommand("darwin", { SHELL: "/bin/zsh" })).toEqual({
      file: "/bin/zsh",
      args: ["-lc", "exec agent-forge studio --ready-json --port 0"],
    });
  });

  it("reads a custom command and refuses a malformed one", () => {
    expect(commandFromSettings('{"command":["af","studio"]}')).toEqual({ file: "af", args: ["studio"] });
    expect(commandFromSettings("{}")).toBeNull();
    expect(() => commandFromSettings('{"command":"af studio"}')).toThrow(/list of strings/);
  });
});

describe("ready line", () => {
  it("ignores other output", () => {
    expect(parseReadyLine("Welcome to Ubuntu")).toBeNull();
    expect(parseReadyLine('{"event":"other"}')).toBeNull();
    expect(parseReadyLine(JSON.stringify(READY))?.origin).toBe("http://127.0.0.1:4100");
  });

  it("refuses an address outside this computer", () => {
    expect(() => parseReadyLine(JSON.stringify({ ...READY, connect_url: "http://example.com/" }))).toThrow();
  });
});

describe("bridge process", () => {
  it("finds the ready line after a greeting and stops when stdin closes", async () => {
    const onExit = vi.fn();
    const bridge = new StudioBridge(onExit);
    const script = `console.log("hello");console.log(${JSON.stringify(JSON.stringify(READY))});process.stdin.resume()`;
    expect((await bridge.start(node(script), process.cwd())).connectUrl).toBe(READY.connect_url);
    await bridge.stop();
    expect(onExit).not.toHaveBeenCalled();
  });

  it("reports why Studio did not start", async () => {
    const bridge = new StudioBridge(vi.fn());
    await expect(bridge.start(node('console.error("no UI");process.exit(3)'), process.cwd())).rejects.toThrow(
      /exit code 3[\s\S]*no UI/,
    );
    await expect(bridge.start({ file: "/no/such/program", args: [] }, process.cwd())).rejects.toThrow(/Could not run/);
  });

  it("reports a crash after the start", async () => {
    const crashed = new Promise<string>((resolve) => {
      const script = `console.log(${JSON.stringify(JSON.stringify(READY))});setTimeout(()=>{console.error("boom");process.exit(1)},50)`;
      void new StudioBridge(resolve).start(node(script), process.cwd());
    });
    expect(await crashed).toContain("boom");
  });
});

describe("page policy", () => {
  it("opens only web links", () => {
    expect(isWebLink("https://github.com")).toBe(true);
    expect(isWebLink("file:///etc/passwd")).toBe(false);
    expect(isWebLink("vscode://x")).toBe(false);
  });

  it("gives permissions to Studio's origin only", () => {
    const origin = "http://127.0.0.1:4100";
    expect(mayUsePermission("clipboard-sanitized-write", `${origin}/`, origin)).toBe(true);
    expect(mayUsePermission("clipboard-sanitized-write", "http://127.0.0.1:4200/", origin)).toBe(false);
    expect(mayUsePermission("media", `${origin}/`, origin)).toBe(false);
  });

  it("opens one link per second", () => {
    let time = 0;
    const allowed = linkLimiter(() => time);
    expect([allowed(), allowed()]).toEqual([true, false]);
    time = 1_000;
    expect(allowed()).toBe(true);
  });
});
