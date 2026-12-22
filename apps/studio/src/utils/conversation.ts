import type { TimelineEntry } from "../hooks/useAcpSession";

/**
 * The conversation as Markdown: each message under its speaker, tool calls
 * as one line each. Thoughts and receipts are left out.
 */
export function conversationMarkdown(timeline: TimelineEntry[]): string {
  const parts: string[] = [];
  let speaker = "Agent";
  for (const entry of timeline) {
    if (entry.kind === "user") speaker = entry.role === "supervisor" ? "Super-Agent" : "Agent";
    if (entry.kind === "user" && entry.text.trim()) {
      parts.push(`**You:**\n\n${entry.text.trim()}`);
    } else if (entry.kind === "assistant" && entry.text.trim()) {
      parts.push(`**${speaker}:**\n\n${entry.text.trim()}`);
    } else if (entry.kind === "tool") {
      parts.push(`_${entry.title} (${entry.status})_`);
    } else if (entry.kind === "error") {
      parts.push(`_Error: ${entry.error.title}_`);
    }
  }
  return parts.join("\n\n");
}
