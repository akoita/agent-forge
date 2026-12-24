import { describe, expect, it, vi } from "vitest";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { parseReadyLine, StudioBridge, waitUntilReachable } from "../src/bridge.js";
import { commandFromSettings, defaultCommand, SETTINGS_TEMPLATE } from "../src/command.js";
import { editMenuFor } from "../src/editmenu.js";
import { isWebLink, linkLimiter, mayAskToPaste, mayUsePermission } from "../src/policy.js";
import { shippedRuntime, type Runner } from "../src/runtime.js";
import { altTap, overlayColors } from "../src/titlebar.js";

const READY = { event: "agent-forge-studio-ready", connect_url: "http://127.0.0.1:4100/#token=t" };
const reached = () => Promise.resolve();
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
    expect(commandFromSettings(JSON.stringify(SETTINGS_TEMPLATE))).toBeNull();
    expect(() => commandFromSettings('{"command":"af studio"}')).toThrow(/list of strings/);
  });
});

describe("shipped Agent Forge", () => {
  const folder = () => mkdtempSync(path.join(tmpdir(), "af it's-"));

  it("is absent from a checkout", () => {
    expect(shippedRuntime(folder(), "linux", {})).toBeNull();
    expect(shippedRuntime(folder(), "win32", {})).toBeNull();
  });

  it("runs from the app's own folder through the login shell", async () => {
    const resources = folder();
    mkdirSync(path.join(resources, "runtime/bin"), { recursive: true });
    writeFileSync(path.join(resources, "runtime/bin/python3"), "");
    const command = await shippedRuntime(resources, "linux", { SHELL: "/bin/bash" })!.prepare();
    expect(command.file).toBe("/bin/bash");
    const quoted = path.join(resources, "runtime/bin/python3").replace("'", "'\\''");
    expect(command.args[1]).toBe(`exec '${quoted}' -I -B -m agent_forge.cli studio --ready-json --port 0`);
  });

  it("is unpacked in WSL once, and reports why it could not be", async () => {
    const resources = folder();
    const archive = path.join(resources, "runtime-0.22.0-0123456789ab.tar.gz");
    writeFileSync(archive, "");
    const runtime = shippedRuntime(resources, "win32", {})!;
    const calls: { script: string; input: string | undefined }[] = [];
    const answers = (...codes: number[]): Runner => async (command, input) => {
      calls.push({ script: command.args.slice(3).join(" "), input });
      return { code: codes.shift()!, output: "no space left" };
    };
    const python = ".local/share/agent-forge-desktop/0.22.0-0123456789ab/bin/python3";
    const command = await runtime.prepare(answers(1, 0));
    expect(calls[0]!.script).toBe(`test -x ${python}`);
    expect(calls[1]!.input).toBe(archive);
    expect(calls[1]!.script).not.toContain('"');
    expect(command.args.at(-1)).toContain(`exec ~/${python} -I -B`);

    calls.length = 0;
    expect(await runtime.prepare(answers(0))).toEqual(command);
    expect(calls).toHaveLength(1);
    await expect(runtime.prepare(answers(1, 2))).rejects.toThrow(/exit code 2[^]*no space left/);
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
    const bridge = new StudioBridge(onExit, reached);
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
      void new StudioBridge(resolve, reached).start(node(script), process.cwd());
    });
    expect(await crashed).toContain("boom");
  });
});

describe("reaching Studio", () => {
  it("waits for a port that opens after the ready line, as in WSL", async () => {
    const server = createServer((_request, response) => response.end("ok"));
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    const { port } = server.address() as AddressInfo;
    await new Promise((done) => server.close(done));
    setTimeout(() => server.listen(port, "127.0.0.1"), 400);
    const before = Date.now();
    await waitUntilReachable(`http://127.0.0.1:${port}`, 5_000);
    expect(Date.now() - before).toBeGreaterThan(300);
    server.closeAllConnections();
    server.close();
  });

  it("says so and stops Studio when it never answers", async () => {
    const onExit = vi.fn();
    const bridge = new StudioBridge(onExit, () => Promise.reject(new Error("cannot reach it")));
    const script = `console.log(${JSON.stringify(JSON.stringify(READY))});process.stdin.resume()`;
    await expect(bridge.start(node(script), process.cwd())).rejects.toThrow(/cannot reach it/);
    await bridge.stop();
    expect(onExit).not.toHaveBeenCalled();
  });
});

describe("merged title bar", () => {
  const key = (type: string, name: string, control = false) => ({ type, key: name, control, shift: false, meta: false });

  it("opens the menu for Alt alone, not for AltGr, a shortcut or Alt+Tab", () => {
    const tapped = altTap();
    expect([tapped(key("keyDown", "Alt")), tapped(key("keyUp", "Alt"))]).toEqual([false, true]);
    tapped(key("keyDown", "Alt"));
    tapped(key("keyDown", "f"));
    expect(tapped(key("keyUp", "Alt"))).toBe(false);
    tapped(key("keyDown", "Alt", true));
    expect(tapped(key("keyUp", "Alt"))).toBe(false);
    tapped(key("keyDown", "Alt"));
    tapped(null);
    expect(tapped(key("keyUp", "Alt"))).toBe(false);
  });

  it("keeps the window buttons readable on either theme", () => {
    expect(overlayColors("#fff").symbolColor).toBe("#1f2328");
    expect(overlayColors("#ffffff").symbolColor).toBe("#1f2328");
    expect(overlayColors("#16181d").symbolColor).toBe("#e6e8eb");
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

  it("lets only Studio's own page ask to paste, and never grants reading the clipboard", () => {
    const origin = "http://127.0.0.1:4100";
    expect(mayUsePermission("clipboard-read", `${origin}/`, origin)).toBe(false);
    expect(mayAskToPaste("clipboard-read", true, `${origin}/`, origin)).toBe(true);
    expect(mayAskToPaste("clipboard-read", false, `${origin}/`, origin)).toBe(false);
    expect(mayAskToPaste("clipboard-read", true, "http://127.0.0.1:4200/", origin)).toBe(false);
    expect(mayAskToPaste("media", true, `${origin}/`, origin)).toBe(false);
  });

  it("offers what the clicked place can do in the right-click menu", () => {
    const editFlags = { canCut: false, canCopy: false, canPaste: true, canSelectAll: true };
    const field = editMenuFor({ isEditable: true, selectionText: "", editFlags });
    expect(field.map((item) => [item.role, item.enabled])).toEqual([
      ["cut", false],
      ["copy", false],
      ["paste", true],
      [undefined, undefined],
      ["selectAll", true],
    ]);
    const copyable = { ...editFlags, canCopy: true };
    expect(editMenuFor({ isEditable: false, selectionText: "text", editFlags: copyable })).toEqual([{ role: "copy" }]);
    expect(editMenuFor({ isEditable: false, selectionText: "", editFlags: copyable })).toEqual([]);
  });

  it("opens one link per second", () => {
    let time = 0;
    const allowed = linkLimiter(() => time);
    expect([allowed(), allowed()]).toEqual([true, false]);
    time = 1_000;
    expect(allowed()).toBe(true);
  });
});
