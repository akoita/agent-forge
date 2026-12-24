/** Updating the app from its GitHub releases, one click at a time (ADR-062). */
import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { mkdir, open, rm } from "node:fs/promises";
import path from "node:path";

/** What Studio's page shows. `waiting` ends by itself once nothing would be lost. */
export type UpdatePhase = "none" | "available" | "downloading" | "waiting" | "installing";

export interface UpdateState {
  current: string;
  /** The newer version, or null while none is known. */
  version: string | null;
  notesUrl: string | null;
  phase: UpdatePhase;
  /** Of the download, in percent. */
  progress: number;
  /** Why an update waits. */
  waitsFor: "agents" | "unsaved" | null;
  /** The last check that ended; null before the first one. */
  lastCheck: "ok" | "failed" | null;
  checking: boolean;
  automatic: boolean;
}

export interface Installer {
  file: string;
  sha256: string;
}

interface Release {
  version: string;
  file: { name: string; url: string; size: number };
  sumsUrl: string;
}

export interface UpdaterOptions {
  version: string;
  /** The project's page on GitHub, such as https://github.com/owner/name. */
  project: string;
  /** The end of this computer's installer name; null when releases have none for it. */
  suffix: string | null;
  /** Where the installer goes. Emptied when the app starts. */
  folder: string;
  automatic: boolean;
  fetch: (url: string, init?: RequestInit) => Promise<Response>;
  /** Agent turns and threads that run now. */
  running: () => Promise<number>;
  /** Whether a window holds edits or a prompt that a restart would lose. */
  unsaved: () => boolean;
  /** Start the installer and end the app. */
  install: (installer: Installer) => Promise<void>;
  onState: (state: UpdateState) => void;
  /** Tell the user why an update they asked for did not happen. */
  onFailure: (version: string, reason: string) => void;
  pollMs?: number;
  stallMs?: number;
}

const DAY = 24 * 60 * 60 * 1_000;
const HOUR = 60 * 60 * 1_000;
const SUMS = "SHA256SUMS.txt";
/** Far above any installer, so a wrong size cannot fill the disk. */
const MAX_SIZE = 1_000_000_000;

export function installerSuffix(platform: NodeJS.Platform, arch: string): string | null {
  const suffixes: Record<string, string> = {
    "win32-x64": "win-x64.exe",
    "linux-x64": "linux-amd64.deb",
    "darwin-arm64": "mac-arm64.dmg",
  };
  return suffixes[`${platform}-${arch}`] ?? null;
}

const VERSION = /^(\d+)\.(\d+)\.(\d+)$/;

export function isNewer(candidate: string, current: string): boolean {
  const [a, b] = [VERSION.exec(candidate), VERSION.exec(current)];
  if (!a || !b) return false;
  for (const part of [1, 2, 3]) {
    const difference = Number(a[part]) - Number(b[part]);
    if (difference !== 0) return difference > 0;
  }
  return false;
}

/** This computer's installer in GitHub's answer; null when the release has none, or not yet. */
export function readRelease(data: unknown, project: string, suffix: string): Release | null {
  const { tag_name: tag, assets } = (data ?? {}) as { tag_name?: unknown; assets?: unknown };
  if (typeof tag !== "string" || !VERSION.test(tag.slice(1)) || tag[0] !== "v" || !Array.isArray(assets)) return null;
  const version = tag.slice(1);
  const base = `${project}/releases/download/${tag}/`;
  const name = `agent-forge-studio-${version}-${suffix}`;
  const find = (wanted: string) =>
    (assets as { name?: unknown; size?: unknown; browser_download_url?: unknown }[]).find(
      (asset) => asset.name === wanted && asset.browser_download_url === base + wanted,
    );
  const size = find(name)?.size;
  if (!find(SUMS) || typeof size !== "number" || size <= 0 || size > MAX_SIZE) return null;
  return { version, file: { name, url: base + name, size }, sumsUrl: base + SUMS };
}

export function checksumOf(sums: string, name: string): string | null {
  for (const line of sums.split(/\r?\n/)) {
    const match = /^([0-9a-f]{64}) [ *](.+)$/.exec(line);
    if (match?.[2] === name) return match[1]!;
  }
  return null;
}

/** Whether the file still is the one that was checked. Asked again right before it runs. */
export async function matches({ file, sha256 }: Installer): Promise<boolean> {
  const hash = createHash("sha256");
  try {
    for await (const chunk of createReadStream(file)) hash.update(chunk as Buffer);
  } catch {
    return false;
  }
  return hash.digest("hex") === sha256;
}

export class Updater {
  private readonly api: string;
  private state: UpdateState;
  private release: Release | null = null;
  private checkedAt = -Infinity;
  private cancelled: AbortController | null = null;
  private timer: NodeJS.Timeout | undefined;

  constructor(private readonly options: UpdaterOptions) {
    this.api = `${options.project.replace("https://github.com/", "https://api.github.com/repos/")}/releases/latest`;
    this.state = {
      current: options.version,
      version: null,
      notesUrl: null,
      phase: "none",
      progress: 0,
      waitsFor: null,
      lastCheck: null,
      checking: false,
      automatic: options.automatic,
    };
  }

  get current(): UpdateState {
    return this.state;
  }

  /** Empty the folder, then check now and once a day while checks are on. */
  async start(): Promise<void> {
    await rm(this.options.folder, { recursive: true, force: true }).catch(() => undefined);
    this.checkIfDue();
    // Hourly, so a computer that slept or was offline catches up.
    this.timer = setInterval(() => this.checkIfDue(), HOUR);
  }

  stop(): void {
    clearInterval(this.timer);
    this.cancel();
  }

  setAutomatic(automatic: boolean): void {
    this.set({ automatic });
    this.checkIfDue();
  }

  private checkIfDue(): void {
    if (this.state.automatic && Date.now() - this.checkedAt >= DAY) void this.check();
  }

  async check(): Promise<void> {
    const { suffix, project, version, fetch } = this.options;
    if (this.state.checking || !["none", "available"].includes(this.state.phase)) return;
    this.set({ checking: true });
    try {
      const response = await fetch(this.api, {
        headers: { accept: "application/vnd.github+json" },
        signal: AbortSignal.timeout(30_000),
      });
      if (!response.ok) throw new Error(`GitHub answered ${response.status}`);
      const release = suffix ? readRelease(await response.json(), project, suffix) : null;
      this.checkedAt = Date.now();
      this.release = release && isNewer(release.version, version) ? release : null;
      this.set({
        checking: false,
        lastCheck: "ok",
        version: this.release?.version ?? null,
        notesUrl: this.release ? `${project}/releases/tag/v${this.release.version}` : null,
        phase: this.release ? "available" : "none",
      });
    } catch {
      // Offline, or GitHub limits requests: the next check tries again.
      this.set({ checking: false, lastCheck: "failed" });
    }
  }

  /** The user's click: download, check, wait for a quiet moment, install. */
  async update(): Promise<void> {
    const { release } = this;
    if (!release || this.state.phase !== "available") return;
    const cancelled = new AbortController();
    this.cancelled = cancelled;
    try {
      this.set({ phase: "downloading", progress: 0 });
      const installer = await this.download(release, cancelled.signal);
      await this.quiet(cancelled.signal);
      this.cancelled = null;
      this.set({ phase: "installing", waitsFor: null });
      await this.options.install(installer);
    } catch (error) {
      this.cancelled = null;
      this.set({ phase: "available", waitsFor: null });
      if (!cancelled.signal.aborted) this.options.onFailure(release.version, (error as Error).message);
    }
  }

  /** Take the click back, until the installer starts. */
  cancel(): void {
    this.cancelled?.abort();
  }

  private async download(release: Release, cancelled: AbortSignal): Promise<Installer> {
    const { folder } = this.options;
    const { name, url, size } = release.file;
    const sums = await this.get(release.sumsUrl, AbortSignal.any([cancelled, AbortSignal.timeout(30_000)]));
    const sha256 = checksumOf(await sums.text(), name);
    if (!sha256) throw new Error(`The release lists no checksum for ${name}.`);
    const installer = { file: path.join(folder, name), sha256 };
    if (await matches(installer)) return installer; // From an update that was cancelled while it waited.

    const stalled = new AbortController();
    const stall = setTimeout(() => stalled.abort(), this.options.stallMs ?? 60_000);
    await mkdir(folder, { recursive: true, mode: 0o700 });
    const target = await open(installer.file, "w", 0o600);
    try {
      const response = await this.get(url, AbortSignal.any([cancelled, stalled.signal]));
      let received = 0;
      for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
        stall.refresh();
        received += chunk.length;
        if (received > size) break;
        await target.write(chunk);
        const progress = Math.floor((100 * received) / size);
        if (progress !== this.state.progress) this.set({ progress });
      }
    } catch (error) {
      throw stalled.signal.aborted ? new Error("The download stopped. Check your connection.") : error;
    } finally {
      clearTimeout(stall);
      await target.close();
    }
    cancelled.throwIfAborted();
    if (await matches(installer)) return installer;
    await rm(installer.file, { force: true });
    throw new Error("The downloaded file does not match its published checksum, so it was deleted.");
  }

  private async get(url: string, signal: AbortSignal): Promise<Response> {
    const response = await this.options.fetch(url, { signal });
    if (!response.ok || !response.body) throw new Error(`GitHub answered ${response.status} for ${url}`);
    return response;
  }

  /** Resolve once no agent runs and no window holds unsaved work. */
  private async quiet(cancelled: AbortSignal): Promise<void> {
    for (;;) {
      const waitsFor = (await this.options.running()) > 0 ? "agents" : this.options.unsaved() ? "unsaved" : null;
      cancelled.throwIfAborted();
      if (!waitsFor) return;
      if (this.state.phase !== "waiting" || this.state.waitsFor !== waitsFor) this.set({ phase: "waiting", waitsFor });
      await new Promise((done) => setTimeout(done, this.options.pollMs ?? 2_000));
      cancelled.throwIfAborted();
    }
  }

  private set(change: Partial<UpdateState>): void {
    this.state = { ...this.state, ...change };
    this.options.onState(this.state);
  }
}
