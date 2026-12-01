/**
 * Where a link or image in a workspace Markdown file points. The preview acts
 * only on these kinds, so anything it cannot classify is shown as plain text.
 */
export type MarkdownTarget =
  | { kind: "anchor"; fragment: string }
  | { kind: "workspace"; path: string; fragment: string }
  | { kind: "external"; href: string }
  | { kind: "blocked" };

const SCHEME = /^[a-z][a-z0-9+.-]*:/i;
const EXTERNAL_SCHEMES = new Set(["http:", "https:", "mailto:"]);

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/**
 * Resolve `href` against the folder of `fromFile`, both workspace-relative.
 * A leading `/` means the workspace root, as on GitHub. Returns null when the
 * result would leave the workspace.
 */
export function resolveWorkspacePath(fromFile: string, href: string): string | null {
  const base = href.startsWith("/") ? [] : fromFile.split("/").slice(0, -1);
  const parts = [...base];
  for (const segment of href.split("/")) {
    if (!segment || segment === ".") {
      continue;
    }
    if (segment === "..") {
      if (parts.length === 0) {
        return null;
      }
      parts.pop();
      continue;
    }
    parts.push(safeDecode(segment));
  }
  if (parts.length === 0 || parts.some((p) => p.includes("\\") || p.includes("\0"))) {
    return null;
  }
  return parts.join("/");
}

/** Classify a link or image URL found in the Markdown file at `fromFile`. */
export function classifyMarkdownUrl(fromFile: string, rawUrl: string): MarkdownTarget {
  const url = rawUrl.trim();
  if (!url) {
    return { kind: "blocked" };
  }
  if (url.startsWith("#")) {
    return { kind: "anchor", fragment: safeDecode(url.slice(1)) };
  }
  if (url.startsWith("//")) {
    return { kind: "blocked" };
  }
  if (SCHEME.test(url)) {
    try {
      const parsed = new URL(url);
      return EXTERNAL_SCHEMES.has(parsed.protocol)
        ? { kind: "external", href: parsed.href }
        : { kind: "blocked" };
    } catch {
      return { kind: "blocked" };
    }
  }
  const hashAt = url.indexOf("#");
  const withoutHash = hashAt >= 0 ? url.slice(0, hashAt) : url;
  const fragment = hashAt >= 0 ? safeDecode(url.slice(hashAt + 1)) : "";
  const queryAt = withoutHash.indexOf("?");
  const pathPart = queryAt >= 0 ? withoutHash.slice(0, queryAt) : withoutHash;
  const path = resolveWorkspacePath(fromFile, pathPart);
  return path ? { kind: "workspace", path, fragment } : { kind: "blocked" };
}

/** GitHub-style heading slug: lower case, punctuation dropped, spaces to dashes. */
export function slugifyHeading(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, "")
    .replace(/\s/g, "-");
}
