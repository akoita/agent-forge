import type { AgentLineMark } from "../state/attribution";

/** The command a line mark's hover link runs to show its turn's receipt. */
export const SHOW_RECEIPT_COMMAND = "agentforge.showReceipt";

const PROMPT_MAX = 160;

/** Escape text so Markdown shows it as written. */
export function escapeMarkdown(text: string): string {
  return text.replace(/[\\`*_{}[\]()#+\-.!|<>~]/g, (ch) => `\\${ch}`);
}

function oneLine(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > PROMPT_MAX ? `${flat.slice(0, PROMPT_MAX - 1)}…` : flat;
}

/** An inline code span; a code span shows backslashes as written, so drop backticks instead. */
function code(text: string): string {
  return `\`${oneLine(text).replace(/`/g, "'")}\``;
}

/** Hover text for a run of agent lines: turn, prompt, verification and a receipt link. */
export function agentLineHover(mark: AgentLineMark): string {
  const lines = mark.start === mark.end ? `line ${mark.start}` : `lines ${mark.start}–${mark.end}`;
  const parts = [`**Agent, turn ${mark.turn}** · wrote ${lines}`];
  if (mark.prompt) parts.push(`> ${escapeMarkdown(oneLine(mark.prompt))}`);
  const check = mark.verification;
  parts.push(
    check
      ? check.passed
        ? `✓ Verified: ${code(check.command)} passed`
        : `✗ Verification failed: ${code(check.command)}${
            check.reason ? ` · ${escapeMarkdown(oneLine(check.reason))}` : ""
          }`
      : "No verification ran in this turn",
  );
  const args = encodeURIComponent(JSON.stringify([mark.turn]));
  parts.push(`[Show the turn's receipt](command:${SHOW_RECEIPT_COMMAND}?${args})`);
  return parts.join("\n\n");
}

/** Gutter class for a mark: failed verification stands out. */
export function agentLineClass(mark: AgentLineMark): string {
  return mark.verification && !mark.verification.passed ? "agent-line-glyph is-failed" : "agent-line-glyph";
}
