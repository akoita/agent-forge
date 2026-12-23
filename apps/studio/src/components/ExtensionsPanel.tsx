import { RefreshCw, ShieldAlert, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type {
  BlockedExtension,
  ConnectionsApi,
  ExtensionHook,
  ExtensionPlugin,
  ExtensionSkill,
  ExtensionsResponse,
} from "../types/workspace";
import { ConnectionsTab } from "./ConnectionsTab";

interface ExtensionsPanelProps {
  open: boolean;
  connected: boolean;
  /** Reads the folder's skills, plugins and hooks; absent when the bridge cannot. */
  load?: () => Promise<ExtensionsResponse>;
  /** The user's connections to services; absent when the bridge cannot manage them. */
  connections?: ConnectionsApi;
  /** Put `/<skill> ` in the prompt box. */
  onUseSkill: (name: string) => void;
  onOpenFile: (path: string) => void;
  onClose: () => void;
}

type Kind = "skills" | "plugins" | "hooks";
type Tab = Kind | "connections";

const TABS: { id: Kind; label: string }[] = [
  { id: "skills", label: "Skills" },
  { id: "plugins", label: "Plugins" },
  { id: "hooks", label: "Hooks" },
];

const EMPTY: ExtensionsResponse = { skills: [], plugins: [], hooks: [], blocked: [], warnings: [] };

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function skillOrigin(skill: ExtensionSkill): string {
  if (skill.plugin) return skill.plugin;
  if (skill.scope === "project") return "Project";
  return skill.scope === "user" ? "You" : "Extra";
}

function SkillCard({
  skill,
  onUse,
  onOpenFile,
}: {
  skill: ExtensionSkill;
  onUse: (name: string) => void;
  onOpenFile: (path: string) => void;
}) {
  return (
    <li className="memory-card extension-card">
      <div className="memory-card-top">
        <span className="extension-name">/{skill.name}</span>
        <span className="extension-tag" title={skill.location}>
          {skillOrigin(skill)}
        </span>
      </div>
      <p className="extension-desc">{skill.description}</p>
      <div className="extension-actions">
        {skill.modelInvocable ? null : <span className="extension-meta">Only when you call it</span>}
        {skill.scope === "project" ? (
          <button type="button" className="composer-link" onClick={() => onOpenFile(skill.location)}>
            Open
          </button>
        ) : null}
        <button
          type="button"
          className="btn-secondary extension-use"
          aria-label={`Use skill ${skill.name}`}
          onClick={() => onUse(skill.name)}
        >
          Use
        </button>
      </div>
    </li>
  );
}

function PluginCard({ plugin }: { plugin: ExtensionPlugin }) {
  const parts = [
    plugin.skills.length ? plural(plugin.skills.length, "skill") : "",
    plugin.mcpServers.length ? plural(plugin.mcpServers.length, "MCP server") : "",
    plugin.hooks ? plural(plugin.hooks, "hook") : "",
  ].filter(Boolean);
  return (
    <li className={`memory-card extension-card${plugin.enabled ? "" : " is-off"}`}>
      <div className="memory-card-top">
        <span className="extension-name">{plugin.name}</span>
        <span className="extension-tag">{plugin.enabled ? plugin.version || "plugin" : "Disabled"}</span>
      </div>
      {plugin.description ? <p className="extension-desc">{plugin.description}</p> : null}
      <p className="extension-meta">{parts.length ? parts.join(" · ") : "Adds nothing yet"}</p>
      <p className="extension-meta extension-path" title={plugin.location}>
        {plugin.location}
      </p>
      {plugin.notes.length > 0 ? (
        <details className="extension-notes">
          <summary>{plural(plugin.notes.length, "item")} skipped</summary>
          <ul>
            {plugin.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </li>
  );
}

function HookCard({ hook }: { hook: ExtensionHook }) {
  return (
    <li className="memory-card extension-card">
      <div className="memory-card-top">
        <span className="extension-name">{hook.standardEvent}</span>
        <span className="extension-tag">{hook.matcher || "every tool"}</span>
      </div>
      <code className="extension-command" title={hook.command}>
        {hook.name || hook.command}
      </code>
      <p className="extension-meta extension-path" title={hook.source}>
        From {hook.source}
      </p>
    </li>
  );
}

function BlockedNotice({ items }: { items: BlockedExtension[] }) {
  if (items.length === 0) return null;
  return (
    <div className="extension-blocked" role="note">
      <ShieldAlert size={14} aria-hidden="true" />
      <div>
        <strong>Not loaded from this project</strong>
        <ul>
          {items.map((item) => (
            <li key={item.path}>{item.path}</li>
          ))}
        </ul>
        <span>
          These run commands on your computer. To allow them, set <code>{items[0].allow}</code> in{" "}
          <code>~/.agent-forge/config.toml</code>.
        </span>
      </div>
    </div>
  );
}

const EMPTY_HINT: Record<Kind, string> = {
  skills: "No skills yet. Add a folder with a SKILL.md file to .agents/skills/ in this project or in your home folder.",
  plugins: "No plugins yet. Put a plugin folder in ~/.agent-forge/plugins/.",
  hooks: "No hooks are active. Add them to ~/.agent-forge/hooks.json or to [hooks] in your config.",
};

/**
 * The folder's skills, plugins and hooks (#626), in the side-panel slot the
 * Sessions and Repo memory panels use. Read-only, except "Use" on a skill.
 */
export function ExtensionsPanel({ open, connected, load, connections, onUseSkill, onOpenFile, onClose }: ExtensionsPanelProps) {
  const [tab, setTab] = useState<Tab>("skills");
  const [reloads, setReloads] = useState(0);
  const [data, setData] = useState<ExtensionsResponse>(EMPTY);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  // `load` is a new closure on every render; keep the latest without reloading for it.
  const loadRef = useRef(load);
  loadRef.current = load;
  const refresh = useCallback(async () => {
    const read = loadRef.current;
    if (!read) return;
    setLoading(true);
    try {
      setData(await read());
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read the extensions.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open && connected) void refresh();
  }, [open, connected, refresh]);

  if (!open) {
    return null;
  }

  const counts: Record<Kind, number> = {
    skills: data.skills.length,
    plugins: data.plugins.length,
    hooks: data.hooks.length,
  };
  const blocked = data.blocked.filter((item) => (tab === "plugins" ? item.kind === "plugin" : item.kind === tab));

  return (
    <aside className="studio-sidebar studio-memory-slot is-extensions" aria-label="Extensions Panel">
      <div className="panel-header session-sidebar-head">
        <span>Extensions</span>
        <span className="session-sidebar-tools">
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Reload extensions"
            title="Read this list again"
            disabled={!connected || loading || !load}
            onClick={() => (tab === "connections" ? setReloads((n) => n + 1) : void refresh())}
          >
            <RefreshCw size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Close extensions"
            title="Close extensions"
            onClick={onClose}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </span>
      </div>

      <div className="extension-tabs" role="tablist" aria-label="Extension kinds">
        {TABS.map(({ id, label }) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            className={`extension-tab${tab === id ? " is-active" : ""}`}
            onClick={() => setTab(id)}
          >
            {label}
            {tab === id ? <span className="extension-count">{counts[id]}</span> : null}
          </button>
        ))}
        {connections ? (
          <button
            type="button"
            role="tab"
            aria-selected={tab === "connections"}
            className={`extension-tab${tab === "connections" ? " is-active" : ""}`}
            onClick={() => setTab("connections")}
          >
            Connections
          </button>
        ) : null}
      </div>

      {tab === "connections" ? (
        connections ? <ConnectionsTab key={reloads} api={connections} connected={connected} /> : null
      ) : (
        <>
          {error ? (
            <p className="extension-error" role="alert">
              {error}
            </p>
          ) : null}
          <BlockedNotice items={blocked} />

          <ul className="memory-list" aria-label={`${tab} list`}>
            {counts[tab] === 0 ? <li className="empty-hint">{loading ? "Reading…" : EMPTY_HINT[tab]}</li> : null}
            {tab === "skills"
              ? data.skills.map((skill) => (
                  <SkillCard key={skill.name} skill={skill} onUse={onUseSkill} onOpenFile={onOpenFile} />
                ))
              : null}
            {tab === "plugins" ? data.plugins.map((plugin) => <PluginCard key={plugin.name} plugin={plugin} />) : null}
            {tab === "hooks"
              ? data.hooks.map((hook, idx) => <HookCard key={`${hook.event}:${hook.command}:${idx}`} hook={hook} />)
              : null}
          </ul>

          {tab === "skills" && data.skills.length > 0 ? (
            <p className="extension-foot">
              Type <kbd>/</kbd> in the prompt box to pick a skill. The agent also loads one when a task fits.
            </p>
          ) : null}
        </>
      )}
    </aside>
  );
}
