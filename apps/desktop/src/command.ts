/** The command that starts Studio on this computer. */

export interface LaunchCommand {
  file: string;
  args: string[];
}

export const STUDIO_ARGS = "studio --ready-json --port 0";

/**
 * Apps started from a desktop icon get a bare PATH, so Studio runs through a
 * login shell. Agent Forge does not run on Windows itself: there the shell is
 * the one in WSL 2.
 */
export function defaultCommand(platform: NodeJS.Platform, env: NodeJS.ProcessEnv): LaunchCommand {
  const script = `exec agent-forge ${STUDIO_ARGS}`;
  if (platform === "win32") {
    return { file: "wsl.exe", args: ["--cd", "~", "-e", "bash", "-lc", script] };
  }
  return { file: env.SHELL || "/bin/sh", args: ["-lc", script] };
}

/** Read `{"command": ["program", "arg", ...]}` from the settings file; null to use the app's own. */
export function commandFromSettings(text: string): LaunchCommand | null {
  const settings: unknown = JSON.parse(text);
  if (typeof settings !== "object" || settings === null || !("command" in settings)) return null;
  const { command } = settings;
  if (command === null) return null;
  if (!Array.isArray(command) || command.length === 0 || !command.every((part) => typeof part === "string")) {
    throw new Error('"command" must be a list of strings, such as ["/path/to/agent-forge", "studio"].');
  }
  const [file, ...args] = command as [string, ...string[]];
  return { file, args };
}

/** Whether the app looks for updates by itself. On unless the settings file says no. */
export function checksForUpdates(text: string): boolean {
  try {
    return (JSON.parse(text) as { checkForUpdates?: unknown } | null)?.checkForUpdates !== false;
  } catch {
    return true;
  }
}

/** The settings file with the choice in it. Throws rather than lose a file it cannot read. */
export function withChecksForUpdates(text: string, on: boolean): string {
  const settings: unknown = JSON.parse(text);
  if (typeof settings !== "object" || settings === null) throw new Error("The settings file is not a JSON object.");
  return `${JSON.stringify({ ...settings, checkForUpdates: on }, null, 2)}\n`;
}

/** What a new settings file holds: no command, and an example to copy. */
export const SETTINGS_TEMPLATE = {
  checkForUpdates: true,
  command: null,
  example: ["/path/to/agent-forge", ...STUDIO_ARGS.split(" ")],
};
