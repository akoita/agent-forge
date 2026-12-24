import { createContext, Fragment, useContext, type ReactNode } from "react";
import { Globe, SlidersHorizontal } from "lucide-react";
import type { SuperThread } from "../types/workspace";

/** A part of the thread settings to scroll to. */
export type ThreadSettingsPart = "network";

/** Opens the thread settings from anywhere in the chat; `null` where there are none. */
export const OpenThreadSettings = createContext<((part?: ThreadSettingsPart) => void) | null>(null);

/** What reports call the settings, as the screen does. Lowercase prose does not match. */
const NAMES = /(Thread settings|Thread network)/;
/** The link target `linkThreadSettings` writes. It opens a panel and changes nothing. */
const HREF = { "Thread settings": "#thread-settings", "Thread network": "#thread-settings-network" } as const;

export function threadSettingsPart(href: string | undefined): { part?: ThreadSettingsPart } | null {
  if (href === HREF["Thread settings"]) return {};
  return href === HREF["Thread network"] ? { part: "network" } : null;
}

interface MarkdownNode {
  type: string;
  value?: string;
  url?: string;
  children?: MarkdownNode[];
}

/** Remark plugin: the names of the thread settings become links, outside code and other links. */
export function linkThreadSettings() {
  const walk = (node: MarkdownNode): void => {
    if (!node.children || node.type === "link" || node.type === "linkReference") return;
    node.children = node.children.flatMap((child) => {
      if (child.type !== "text" || !child.value || !NAMES.test(child.value)) {
        walk(child);
        return [child];
      }
      return child.value
        .split(NAMES)
        .filter(Boolean)
        .map((value): MarkdownNode => {
          const text = { type: "text", value };
          return value in HREF ? { type: "link", url: HREF[value as keyof typeof HREF], children: [text] } : text;
        });
    });
  };
  return walk;
}

export function ThreadSettingsLink({ part, children }: { part?: ThreadSettingsPart; children: ReactNode }) {
  const open = useContext(OpenThreadSettings);
  if (!open) return <>{children}</>;
  return (
    <button type="button" className="link-button" title="Open the thread settings" onClick={() => open(part)}>
      {children}
    </button>
  );
}

/** Plain text whose mentions of the thread settings open them. */
export function TextWithSettingsLinks({ text }: { text: string }) {
  return (
    <>
      {text.split(NAMES).map((piece, idx) =>
        piece in HREF ? (
          <ThreadSettingsLink key={idx} {...threadSettingsPart(HREF[piece as keyof typeof HREF])}>
            {piece}
          </ThreadSettingsLink>
        ) : (
          <Fragment key={idx}>{piece}</Fragment>
        ),
      )}
    </>
  );
}

/** On a thread that stopped without a download it wanted: the setting that allows it. */
export function ThreadNetworkNote({ thread }: { thread: SuperThread }) {
  const open = useContext(OpenThreadSettings);
  if (!thread.lacked_network || !open) return null;
  return (
    <div className="thread-network-note" role="note" aria-label="Thread network">
      <Globe size={14} aria-hidden="true" />
      <span>Threads have no network, and this one needed a download.</span>
      <button type="button" className="super-btn" onClick={() => open("network")}>
        Change thread network
      </button>
    </div>
  );
}

/** Beside the prompt box's own settings: where the threads' settings are. */
export function ThreadSettingsChip({ onOpen }: { onOpen: () => void }) {
  return (
    <button
      type="button"
      className="composer-chip-more composer-chip-threads"
      title="How threads are checked, what happens when they finish, and what they can download"
      onClick={onOpen}
    >
      <SlidersHorizontal size={12} strokeWidth={1.8} aria-hidden="true" /> Thread settings
    </button>
  );
}
