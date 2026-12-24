import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { checksForUpdates, withChecksForUpdates } from "../src/command.js";
import { installDeb } from "../src/installer.js";
import { quitWarning } from "../src/quit.js";
import { checksumOf, installerSuffix, isNewer, matches, readRelease, Updater, type UpdateState, type UpdaterOptions } from "../src/updates.js";

const PROJECT = "https://github.com/akoita/agent-forge";
const SUFFIX = "linux-amd64.deb";
const NAME = `agent-forge-studio-0.23.0-${SUFFIX}`;
const BASE = `${PROJECT}/releases/download/v0.23.0/`;
const CONTENT = "the new version";
const sha = (text: string) => createHash("sha256").update(text).digest("hex");
const RELEASE = {
  tag_name: "v0.23.0",
  assets: [
    { name: NAME, size: CONTENT.length, browser_download_url: BASE + NAME },
    { name: "SHA256SUMS.txt", size: 90, browser_download_url: `${BASE}SHA256SUMS.txt` },
  ],
};

function setup(change: Partial<UpdaterOptions> = {}, answers: Record<string, () => Response> = {}) {
  const pages: Record<string, () => Response> = {
    "https://api.github.com/repos/akoita/agent-forge/releases/latest": () => Response.json(RELEASE),
    [`${BASE}SHA256SUMS.txt`]: () => new Response(`${sha("other")}  other.whl\n${sha(CONTENT)}  ${NAME}\n`),
    [BASE + NAME]: () => new Response(CONTENT),
    ...answers,
  };
  const folder = path.join(mkdtempSync(path.join(tmpdir(), "af-update-")), "update");
  const phases: string[] = [];
  const options = {
    version: "0.22.0",
    project: PROJECT,
    suffix: SUFFIX,
    folder,
    automatic: true,
    fetch: vi.fn(async (url: string) => pages[url]!()),
    running: vi.fn(async () => 0),
    unsaved: vi.fn(() => false),
    install: vi.fn(async () => undefined),
    onState: (state: UpdateState) => {
      const phase = state.waitsFor ? `${state.phase}:${state.waitsFor}` : state.phase;
      if (phases.at(-1) !== phase) phases.push(phase);
    },
    onFailure: vi.fn(),
    pollMs: 5,
    ...change,
  } satisfies UpdaterOptions;
  return { updater: new Updater(options), options, phases, file: path.join(folder, NAME) };
}

describe("finding a release", () => {
  it("compares versions by number and refuses anything else", () => {
    expect(isNewer("0.23.0", "0.22.9")).toBe(true);
    expect(isNewer("0.10.0", "0.9.0")).toBe(true);
    expect(isNewer("0.22.0", "0.22.0")).toBe(false);
    expect(isNewer("0.21.0", "0.22.0")).toBe(false);
    expect(isNewer("1.0.0-beta", "0.22.0")).toBe(false);
  });

  it("knows the systems that releases have an installer for", () => {
    expect(installerSuffix("win32", "x64")).toBe("win-x64.exe");
    expect(installerSuffix("darwin", "x64")).toBeNull();
  });

  it("ignores a release without this system's installer, its checksums, or its own address", () => {
    expect(readRelease(RELEASE, PROJECT, SUFFIX)?.file.name).toBe(NAME);
    expect(readRelease(RELEASE, PROJECT, "win-x64.exe")).toBeNull();
    expect(readRelease({ ...RELEASE, assets: RELEASE.assets.slice(0, 1) }, PROJECT, SUFFIX)).toBeNull();
    const elsewhere = RELEASE.assets.map((asset) => ({ ...asset, browser_download_url: `https://example.com/${asset.name}` }));
    expect(readRelease({ ...RELEASE, assets: elsewhere }, PROJECT, SUFFIX)).toBeNull();
    expect(readRelease({ ...RELEASE, tag_name: "v0.23.0/../x" }, PROJECT, SUFFIX)).toBeNull();
    expect(readRelease(null, PROJECT, SUFFIX)).toBeNull();
  });

  it("reads the checksum of exactly that file", () => {
    expect(checksumOf(`${sha("a")}  a.deb\n${sha("b")} *b.deb`, "b.deb")).toBe(sha("b"));
    expect(checksumOf(`${sha("a")}  a.deb.txt`, "a.deb")).toBeNull();
  });

  it("offers a newer version without downloading it", async () => {
    const { updater, options } = setup();
    await updater.check();
    expect(updater.current).toMatchObject({ phase: "available", version: "0.23.0", notesUrl: `${PROJECT}/releases/tag/v0.23.0` });
    expect(options.fetch).toHaveBeenCalledOnce();
  });

  it("stays quiet when up to date or offline", async () => {
    const current = setup({ version: "0.23.0" });
    await current.updater.check();
    expect(current.updater.current).toMatchObject({ phase: "none", version: null, lastCheck: "ok" });
    const offline = setup({ fetch: () => Promise.reject(new Error("offline")) });
    await offline.updater.check();
    expect(offline.updater.current).toMatchObject({ phase: "none", lastCheck: "failed", checking: false });
    expect(offline.options.onFailure).not.toHaveBeenCalled();
  });

  it("checks at the start only while checks are on", async () => {
    const off = setup({ automatic: false });
    await off.updater.start();
    expect(off.options.fetch).not.toHaveBeenCalled();
    off.updater.setAutomatic(true);
    expect(off.options.fetch).toHaveBeenCalledOnce();
    off.updater.stop();
  });
});

describe("updating", () => {
  it("installs the checked file", async () => {
    const { updater, options, phases, file } = setup();
    await updater.check();
    await updater.update();
    expect(options.install).toHaveBeenCalledWith({ file, sha256: sha(CONTENT) });
    expect(readFileSync(file, "utf8")).toBe(CONTENT);
    expect(phases).toEqual(["none", "available", "downloading", "installing"]);
  });

  it.each([
    ["changed", "THE new version"],
    ["cut short", "the new"],
    ["too long", `${CONTENT} and more`],
  ])("deletes a %s download and never runs it", async (_name, body) => {
    const { updater, options, file } = setup({}, { [BASE + NAME]: () => new Response(body) });
    await updater.check();
    await updater.update();
    expect(options.install).not.toHaveBeenCalled();
    expect(existsSync(file)).toBe(false);
    expect(options.onFailure).toHaveBeenCalledWith("0.23.0", expect.stringMatching(/does not match its published checksum/));
    expect(updater.current.phase).toBe("available");
  });

  it("waits for agents, then for unsaved work", async () => {
    let [running, unsaved] = [2, true];
    const { updater, options, phases } = setup({ running: async () => running, unsaved: () => unsaved });
    await updater.check();
    const done = updater.update();
    await vi.waitFor(() => expect(updater.current.waitsFor).toBe("agents"));
    running = 0;
    await vi.waitFor(() => expect(updater.current.waitsFor).toBe("unsaved"));
    expect(options.install).not.toHaveBeenCalled();
    unsaved = false;
    await done;
    expect(options.install).toHaveBeenCalledOnce();
    expect(phases.slice(2)).toEqual(["downloading", "waiting:agents", "waiting:unsaved", "installing"]);
  });

  it("can be cancelled while it waits, and keeps the file for the next click", async () => {
    let unsaved = true;
    const { updater, options } = setup({ unsaved: () => unsaved });
    await updater.check();
    const first = updater.update();
    await vi.waitFor(() => expect(updater.current.phase).toBe("waiting"));
    updater.cancel();
    await first;
    expect(updater.current.phase).toBe("available");
    expect(options.onFailure).not.toHaveBeenCalled();
    unsaved = false;
    await updater.update();
    expect(options.install).toHaveBeenCalledOnce();
    expect(options.fetch.mock.calls.filter(([url]) => url === BASE + NAME)).toHaveLength(1);
  });

  it("does not restart when it cannot tell whether an agent runs", async () => {
    const { updater, options } = setup({ running: () => Promise.reject(new Error("no answer")) });
    await updater.check();
    await updater.update();
    expect(options.install).not.toHaveBeenCalled();
    expect(options.onFailure).toHaveBeenCalledWith("0.23.0", "no answer");
  });

  it("gives up on a download that stops", async () => {
    const stuck: UpdaterOptions["fetch"] = async (url, init) => {
      if (!url.endsWith(NAME)) return url.endsWith("latest") ? Response.json(RELEASE) : new Response(`${sha(CONTENT)}  ${NAME}`);
      return new Promise((_resolve, reject) => init!.signal!.addEventListener("abort", () => reject(init!.signal!.reason)));
    };
    const { updater, options } = setup({ fetch: stuck as never, stallMs: 20 });
    await updater.check();
    await updater.update();
    expect(options.onFailure).toHaveBeenCalledWith("0.23.0", expect.stringMatching(/download stopped/));
  });
});

describe("installing", () => {
  const file = (text: string) => {
    const name = path.join(mkdtempSync(path.join(tmpdir(), "af deb-")), "a.deb");
    writeFileSync(name, text);
    return name;
  };

  it("notices a file that changed", async () => {
    expect(await matches({ file: file("a"), sha256: sha("a") })).toBe(true);
    expect(await matches({ file: file("b"), sha256: sha("a") })).toBe(false);
    expect(await matches({ file: "/no/such/file", sha256: sha("a") })).toBe(false);
  });

  it.runIf(process.platform === "linux")("checks the package again as root, before apt sees it", async () => {
    // `env` stands in for pkexec: it runs the same command without a password.
    await expect(installDeb({ file: file("swapped"), sha256: sha("checked") }, "env")).rejects.toThrow(/exit code 1[^]*FAILED/);
    await expect(installDeb({ file: file("a"), sha256: sha("a") }, "/no/such/pkexec")).rejects.toThrow(/ask for permission/);
  });
});

describe("the settings file", () => {
  it("keeps the other settings, and is never overwritten when unreadable", () => {
    expect(checksForUpdates('{"command":null}')).toBe(true);
    const saved = withChecksForUpdates('{"command":["af"]}', false);
    expect(JSON.parse(saved)).toEqual({ command: ["af"], checkForUpdates: false });
    expect(checksForUpdates(saved)).toBe(false);
    expect(() => withChecksForUpdates("{oops", true)).toThrow();
  });
});

describe("quitting", () => {
  it("asks only when an agent would stop or work would be lost", () => {
    expect(quitWarning(0, false)).toBeNull();
    expect(quitWarning(1, false)).toBe("An agent is still working and will stop.");
    expect(quitWarning(3, true)).toBe(
      "3 agents are still working and will stop.\nThis window has unsaved files or an unsent prompt, which will be lost.",
    );
  });
});
