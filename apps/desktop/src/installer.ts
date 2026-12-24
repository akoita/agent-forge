/** How a checked installer replaces the app on each system. */
import { spawn } from "node:child_process";
import type { Installer } from "./updates.js";

/**
 * Runs as root on Debian and Ubuntu. It installs its own copy, checked again,
 * so no other program can swap the file after the password was typed.
 */
const INSTALL_DEB = [
  "set -e",
  "folder=$(mktemp -d)",
  "trap 'rm -rf \"$folder\"' EXIT",
  'cp "$1" "$folder/studio.deb"',
  'echo "$2  $folder/studio.deb" | sha256sum -c --quiet -',
  'chmod 755 "$folder"',
  'chmod 644 "$folder/studio.deb"',
  'DEBIAN_FRONTEND=noninteractive apt-get install -y "$folder/studio.deb"',
].join("\n");

/** Ask for the password in the system's own dialog, and install the package. */
export function installDeb({ file, sha256 }: Installer, sudo = "pkexec"): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(sudo, ["/bin/sh", "-c", INSTALL_DEB, "sh", file, sha256], { stdio: ["ignore", "pipe", "pipe"] });
    let output = "";
    const remember = (text: string): void => void (output = (output + text).slice(-1_000));
    child.stdout.setEncoding("utf8").on("data", remember);
    child.stderr.setEncoding("utf8").on("data", remember);
    child.once("error", (error) => reject(new Error(`Could not ask for permission to install: ${error.message}`)));
    child.once("close", (code) => {
      if (code === 0) resolve();
      else if (code === 126) reject(new Error("You closed the password prompt, so nothing changed."));
      else reject(new Error(`The package was not installed (exit code ${code}).\n\n${output.trim()}`));
    });
  });
}

/** Start the Windows installer, which waits for the app to end, replaces it and starts it again. */
export function startWindowsInstaller({ file }: Installer): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(file, ["--updated", "--force-run"], { detached: true, stdio: "ignore" });
    child.once("error", (error) => reject(new Error(`Could not start the installer: ${error.message}`)));
    child.once("spawn", () => {
      child.unref();
      resolve();
    });
  });
}
