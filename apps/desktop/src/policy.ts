/** What Studio's page may do outside its own window. Everything else is refused. */

/** Copy buttons need this one; Chromium still asks for a user gesture. */
const ALLOWED_PERMISSIONS = new Set(["clipboard-sanitized-write", "notifications"]);

export function originOf(url: string): string | null {
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
}

export function mayUsePermission(permission: string, requestingUrl: string, studioOrigin: string): boolean {
  return ALLOWED_PERMISSIONS.has(permission) && originOf(requestingUrl) === studioOrigin;
}

/**
 * Reading the clipboard is never granted on its own: Studio shows untrusted
 * output. Its page may ask, and the user then confirms each paste.
 */
export function mayAskToPaste(permission: string, isMainFrame: boolean, requestingUrl: string, studioOrigin: string): boolean {
  return permission === "clipboard-read" && isMainFrame && originOf(requestingUrl) === studioOrigin;
}

/** Only web links open in the user's browser: `file:` and custom schemes can start programs. */
export function isWebLink(url: string): boolean {
  try {
    return ["http:", "https:"].includes(new URL(url).protocol);
  } catch {
    return false;
  }
}

/** A previewed app may open windows without a click, so links are limited to one per second. */
export function linkLimiter(now: () => number = Date.now, everyMs = 1_000): () => boolean {
  let last = -Infinity;
  return () => {
    if (now() - last < everyMs) return false;
    last = now();
    return true;
  };
}
