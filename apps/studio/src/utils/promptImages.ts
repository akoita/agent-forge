/**
 * Helpers for images attached to an agent prompt (paste, drop, or file picker).
 *
 * Images travel to the ACP bridge as base64 `image` content blocks. Large
 * images are downscaled in the browser first so the prompt stays small and
 * within provider limits.
 */

/** An image attached to the composer, ready to send as an ACP image block. */
export interface PromptImage {
  id: string;
  name: string;
  mimeType: string;
  /** Base64 payload without the `data:` prefix. */
  data: string;
}

export const SUPPORTED_IMAGE_TYPES: readonly string[] = [
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
];

/** Matches the bridge limit in `agent_forge.acp.protocol`. */
export const MAX_PROMPT_IMAGES = 8;
export const MAX_PROMPT_IMAGE_BYTES = 5 * 1024 * 1024;

/** Longest edge after downscaling; providers resize anything larger anyway. */
const MAX_IMAGE_EDGE = 1568;

let imageCounter = 0;

export function imageDataUrl(image: { mimeType: string; data: string }): string {
  return `data:${image.mimeType};base64,${image.data}`;
}

/** Return the image files from a clipboard or drag-and-drop transfer. */
export function imageFilesFrom(transfer: DataTransfer | null): File[] {
  if (!transfer) {
    return [];
  }
  const files: File[] = [];
  if (transfer.items && transfer.items.length > 0) {
    for (const item of Array.from(transfer.items)) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          files.push(file);
        }
      }
    }
    return files;
  }
  return Array.from(transfer.files ?? []).filter((file) => file.type.startsWith("image/"));
}

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error ?? new Error("Could not read the image."));
    reader.readAsDataURL(blob);
  });
}

function splitDataUrl(dataUrl: string): { mimeType: string; data: string } | null {
  const match = /^data:([^;,]+);base64,(.*)$/s.exec(dataUrl);
  return match ? { mimeType: match[1], data: match[2] } : null;
}

function decodedSize(base64: string): number {
  const padding = base64.endsWith("==") ? 2 : base64.endsWith("=") ? 1 : 0;
  return Math.floor((base64.length * 3) / 4) - padding;
}

async function downscale(file: File, dataUrl: string): Promise<string> {
  // Animated GIFs would lose their frames, so they are sent as-is.
  if (file.type === "image/gif" || typeof createImageBitmap !== "function") {
    return dataUrl;
  }
  try {
    const bitmap = await createImageBitmap(file);
    const longest = Math.max(bitmap.width, bitmap.height);
    if (longest <= MAX_IMAGE_EDGE) {
      bitmap.close();
      return dataUrl;
    }
    const scale = MAX_IMAGE_EDGE / longest;
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      bitmap.close();
      return dataUrl;
    }
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    const outType = file.type === "image/jpeg" ? "image/jpeg" : "image/png";
    const scaled = canvas.toDataURL(outType, 0.9);
    return scaled.startsWith("data:image/") ? scaled : dataUrl;
  } catch {
    return dataUrl;
  }
}

/**
 * Read *file* into a {@link PromptImage}, downscaling large images.
 *
 * @throws Error with a user-facing message when the file is not a supported
 *   image or is still too large after downscaling.
 */
export async function fileToPromptImage(file: File): Promise<PromptImage> {
  if (!SUPPORTED_IMAGE_TYPES.includes(file.type)) {
    throw new Error(`${file.name || "This file"} is not a PNG, JPEG, GIF, or WebP image.`);
  }
  const original = await readAsDataUrl(file);
  const parts = splitDataUrl(await downscale(file, original));
  if (!parts) {
    throw new Error(`Could not read ${file.name || "the image"}.`);
  }
  if (decodedSize(parts.data) > MAX_PROMPT_IMAGE_BYTES) {
    throw new Error(`${file.name || "The image"} is larger than 5 MB.`);
  }
  imageCounter += 1;
  return {
    id: `img-${Date.now()}-${imageCounter}`,
    name: file.name || `pasted-image-${imageCounter}`,
    mimeType: parts.mimeType,
    data: parts.data,
  };
}
