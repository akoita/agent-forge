import { Monitor, Plug, Plus } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import type {
  AvailableConnection,
  ConnectionDetails,
  ConnectionResult,
  ConnectionSummary,
  ConnectionsApi,
  ConnectionsResponse,
  NewConnection,
} from "../types/workspace";
import { openLink } from "../utils/links";
import { visibleText } from "../utils/visibleText";

interface ConnectionsTabProps {
  api: ConnectionsApi;
  connected: boolean;
}

/** The tools that need a decision before any agent can use them. */
function needsReview(details: ConnectionDetails | undefined): boolean {
  return Boolean(details?.tools.some((tool) => tool.needsReview));
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong.";
}

function place(connection: ConnectionSummary): string {
  if (connection.kind !== "web") return visibleText(connection.where);
  try {
    return new URL(connection.where).host;
  } catch {
    return connection.where;
  }
}

function TokenForm({
  title,
  help,
  busy,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  title: string;
  help: string;
  busy: boolean;
  submitLabel: string;
  onSubmit: (token: string) => void;
  onCancel: () => void;
}) {
  const [token, setToken] = useState("");
  const submit = (event: FormEvent): void => {
    event.preventDefault();
    onSubmit(token);
    setToken("");
  };
  return (
    <form className="connection-form" onSubmit={submit}>
      {help ? <p className="extension-meta connection-help">{linked(help)}</p> : null}
      <input
        type="password"
        className="token-input"
        aria-label={`Token for ${title}`}
        placeholder="Paste the token"
        value={token}
        onChange={(event) => setToken(event.target.value)}
        autoComplete="off"
        spellCheck={false}
        data-1p-ignore
        data-lpignore="true"
        autoFocus
      />
      <div className="extension-actions">
        <button type="button" className="btn-quiet" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className="btn-primary" disabled={busy || !token.trim()}>
          {busy ? "Checking…" : submitLabel}
        </button>
      </div>
    </form>
  );
}

/** The catalog's own help text, with its web addresses made clickable. */
function linked(text: string): ReactNode[] {
  return text.split(/(https:\/\/[^\s]+)/).map((part, idx) =>
    part.startsWith("https://") ? (
      <a key={idx} href={part} target="_blank" rel="noopener noreferrer">
        {part.replace("https://", "").replace(/\?.*/, "")}
      </a>
    ) : (
      part
    ),
  );
}

/** Choose which of a server's tools run without asking. */
function ReviewForm({
  details,
  busy,
  onSave,
}: {
  details: ConnectionDetails;
  busy: boolean;
  onSave: (reads: string[]) => void;
}) {
  const [reads, setReads] = useState(
    () => new Set(details.tools.filter((tool) => tool.suggestedRead).map((tool) => tool.name)),
  );
  // On a first look every tool is new, so the mark would say nothing.
  const firstLook = details.tools.every((tool) => tool.needsReview);
  const toggle = (name: string): void => {
    const next = new Set(reads);
    if (!next.delete(name)) next.add(name);
    setReads(next);
  };
  return (
    <form
      className="connection-form"
      onSubmit={(event) => {
        event.preventDefault();
        onSave([...reads]);
      }}
    >
      <p className="connection-lead">
        Tick the tools that may run without asking you. Every other tool asks each time. Ticks already set come from
        your last choice, or from what the server says about itself.
      </p>
      <ul className="connection-tools">
        {details.tools.map((tool) => (
          <li key={tool.name}>
            <label>
              <input type="checkbox" checked={reads.has(tool.name)} onChange={() => toggle(tool.name)} />
              <span className="connection-tool-name">{visibleText(tool.name)}</span>
              {tool.needsReview && !firstLook ? <span className="extension-tag">New or changed</span> : null}
            </label>
            <p className="extension-desc" title={visibleText(tool.description)}>
              {visibleText(tool.description)}
            </p>
          </li>
        ))}
      </ul>
      <div className="extension-actions">
        <button type="submit" className="btn-primary" disabled={busy}>
          {busy ? "Saving…" : "Save choices"}
        </button>
      </div>
    </form>
  );
}

function ToolGroup({ label, names }: { label: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <details className="connection-group">
      <summary>
        {label} <span className="extension-count">{names.length}</span>
      </summary>
      <p className="connection-names">{visibleText(names.join(", "))}</p>
    </details>
  );
}

/** What an agent may do with a connection in the open project. */
function Rules({ details }: { details: ConnectionDetails }) {
  if (details.error) {
    return (
      <p className="connection-note is-error" role="alert">
        {details.error}
      </p>
    );
  }
  const named = (rule: string): string[] => details.tools.filter((tool) => tool.rule === rule).map((tool) => tool.name);
  const limits = Object.entries(details.limits);
  return (
    <div className="connection-rules">
      {details.problem ? <p className="connection-note is-warning">{details.problem}</p> : null}
      {!details.problem && limits.length > 0 ? (
        <p className="extension-meta">Limited to {limits.map(([key, value]) => `${key} ${value}`).join(", ")}</p>
      ) : null}
      <ToolGroup label="Runs without asking" names={named("read")} />
      <ToolGroup label="Asks you each time" names={named("change")} />
      {details.catalog || details.problem ? null : <ToolGroup label="Off" names={named("off")} />}
    </div>
  );
}

function lines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

/** The commands of a command-line tool that run without asking, by their first words. */
function ReadCommandsField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <label>
      Commands that run without asking, one per line
      <textarea
        className="token-input is-code"
        rows={3}
        value={value}
        placeholder={"issue list\npr view"}
        onChange={(event) => onChange(event.target.value)}
        spellCheck={false}
      />
      <span className="extension-meta">Give their first words. Every other command asks you each time.</span>
    </label>
  );
}

const KINDS: { id: ConnectionSummary["kind"]; label: string; hint: string }[] = [
  { id: "web", label: "Web", hint: "An MCP server with an address" },
  { id: "server", label: "Local", hint: "An MCP server that runs on this computer" },
  { id: "program", label: "Command", hint: "A command-line tool you already have, such as gh" },
];

const SIGN_INS = [
  { id: "none", label: "None" },
  { id: "oauth", label: "In my browser" },
  { id: "token", label: "With a token" },
] as const;

/** Describe an MCP server, by address or command, or a command-line tool. */
function OtherServerForm({
  busy,
  onAdd,
  onCancel,
}: {
  busy: boolean;
  onAdd: (connection: NewConnection) => void;
  onCancel: () => void;
}) {
  const [kind, setKind] = useState<ConnectionSummary["kind"]>("web");
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [command, setCommand] = useState("");
  const [program, setProgram] = useState("");
  const [reads, setReads] = useState("");
  const [auth, setAuth] = useState<"none" | "token" | "oauth">("none");
  const [token, setToken] = useState("");
  const [tokenEnv, setTokenEnv] = useState("");
  const [limit, setLimit] = useState("");
  const [confirming, setConfirming] = useState(false);
  const local = kind !== "web";
  const signIns = SIGN_INS.filter((item) => !local || item.id !== "oauth");
  const where = { web: address, server: command, program }[kind].trim();
  const ready = Boolean(name.trim() && where && (auth !== "token" || (token.trim() && (!local || tokenEnv.trim()))));

  const add = (): void => {
    const limits = Object.fromEntries(
      lines(limit).map((line) => {
          const at = line.indexOf("=");
          return at < 0 ? [line, ""] : [line.slice(0, at).trim(), line.slice(at + 1).trim()];
        }),
    );
    onAdd({
      name: name.trim(),
      ...{ web: { url: where }, server: { command: where }, program: { program: where, readCommands: lines(reads) } }[kind],
      auth,
      ...(auth === "token" ? { token, ...(local ? { tokenEnv: tokenEnv.trim() } : {}) } : {}),
      ...(kind === "program" ? {} : { limits }),
    });
  };

  if (confirming) {
    return (
      <div className="memory-card connection-form" role="group" aria-label="Confirm the program">
        <p className="connection-lead">
          {kind === "program"
            ? "Agents will run this program on your computer, with your account. Each command asks you first, except the ones you listed."
            : "This starts a program on your computer, outside the sandbox, now and each time an agent runs. Connect only programs you trust."}
        </p>
        <pre className="approval-input">{visibleText(where)}</pre>
        <div className="extension-actions">
          <button type="button" className="btn-quiet" disabled={busy} onClick={() => setConfirming(false)}>
            Back
          </button>
          <button type="button" className="btn-primary" disabled={busy} onClick={add}>
            {busy ? "Connecting…" : kind === "program" ? "Connect" : "Start and connect"}
          </button>
        </div>
      </div>
    );
  }

  return (
    <form
      className="memory-card connection-form"
      aria-label="Connect something else"
      onSubmit={(event) => {
        event.preventDefault();
        if (local) setConfirming(true);
        else add();
      }}
    >
      <div className="connection-choice" role="group" aria-label="Where the server runs">
        {KINDS.map((item) => (
          <button
            key={item.id}
            type="button"
            className="extension-tab"
            aria-pressed={kind === item.id}
            title={item.hint}
            onClick={() => {
              setKind(item.id);
              if (item.id !== "web" && auth === "oauth") setAuth("none");
            }}
          >
            {item.label}
          </button>
        ))}
      </div>
      <p className="extension-meta">{KINDS.find((item) => item.id === kind)?.hint}</p>
      <label>
        Name
        <input
          className="token-input"
          value={name}
          placeholder="tracker"
          onChange={(event) => setName(event.target.value.toLowerCase())}
          spellCheck={false}
          autoFocus
        />
      </label>
      {kind === "program" ? (
        <>
          <label>
            Program
            <input
              className="token-input is-code"
              value={program}
              placeholder="gh"
              onChange={(event) => setProgram(event.target.value)}
              spellCheck={false}
            />
          </label>
          <ReadCommandsField value={reads} onChange={setReads} />
        </>
      ) : local ? (
        <label>
          Command
          <input
            className="token-input is-code"
            value={command}
            placeholder="npx -y notes-mcp@1.2.0"
            onChange={(event) => setCommand(event.target.value)}
            spellCheck={false}
          />
        </label>
      ) : (
        <label>
          Address
          <input
            className="token-input is-code"
            value={address}
            placeholder="https://mcp.example.com/mcp"
            onChange={(event) => setAddress(event.target.value)}
            spellCheck={false}
          />
        </label>
      )}
      <label>
        Sign-in
        <select className="token-input" value={auth} onChange={(event) => setAuth(event.target.value as typeof auth)}>
          {signIns.map((item) => (
            <option key={item.id} value={item.id}>
              {kind === "program" && item.id === "none" ? "The program's own" : item.label}
            </option>
          ))}
        </select>
      </label>
      {auth === "token" ? (
        <>
          {local ? (
            <label>
              Variable the program reads it from
              <input
                className="token-input is-code"
                value={tokenEnv}
                placeholder="NOTES_TOKEN"
                onChange={(event) => setTokenEnv(event.target.value)}
                spellCheck={false}
              />
            </label>
          ) : null}
          <label>
            Token
            <input
              type="password"
              className="token-input"
              value={token}
              onChange={(event) => setToken(event.target.value)}
              autoComplete="off"
              data-1p-ignore
              data-lpignore="true"
            />
          </label>
        </>
      ) : null}
      {kind === "program" ? null : (
      <details className="extension-notes">
        <summary>Keep it to one place</summary>
        <label>
          Fixed values, one per line
          <textarea
            className="token-input is-code"
            rows={2}
            value={limit}
            placeholder={"team=OPS\nrepo={repo.name}"}
            onChange={(event) => setLimit(event.target.value)}
            spellCheck={false}
          />
        </label>
        <p className="extension-meta">Every call uses these values. A tool that does not take them stays off.</p>
      </details>
      )}
      <div className="extension-actions">
        <button type="button" className="btn-quiet" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className="btn-primary" disabled={busy || !ready}>
          {busy ? "Connecting…" : local ? "Continue" : "Connect"}
        </button>
      </div>
    </form>
  );
}

/**
 * Connect services for the agents (RFC 012), and see what each may do here.
 * The CLI's `agent-forge connections` works on the same connections.
 */
export function ConnectionsTab({ api, connected }: ConnectionsTabProps) {
  const [data, setData] = useState<ConnectionsResponse | null>(null);
  const [details, setDetails] = useState<Record<string, ConnectionDetails>>({});
  /** The card or form that is working, by connection name; "+" is the other-server form. */
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<{ at: string; text: string } | null>(null);
  const [tokenFor, setTokenFor] = useState("");
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState("");
  const [editing, setEditing] = useState<{ name: string; reads: string } | null>(null);
  const [signingIn, setSigningIn] = useState<{ name: string; url: string } | null>(null);

  // `api` can be a new object on every render; keep the latest without reloading for it.
  const apiRef = useRef(api);
  apiRef.current = api;
  const pendingSignIn = useRef("");

  const refresh = useCallback(async () => {
    try {
      setData(await apiRef.current.list());
    } catch (err) {
      setError({ at: "", text: message(err) });
    }
  }, []);

  useEffect(() => {
    if (connected) void refresh();
  }, [connected, refresh]);

  // Leaving the tab gives up a sign-in nobody can see any more.
  useEffect(
    () => () => {
      if (pendingSignIn.current) void apiRef.current.cancelSignIn(pendingSignIn.current).catch(() => undefined);
    },
    [],
  );

  const keep = (result: ConnectionResult): void => {
    const found = result.connection;
    if (found) setDetails((prev) => ({ ...prev, [found.name]: found }));
  };

  const run = async (at: string, name: string, action: () => Promise<ConnectionResult>): Promise<boolean> => {
    setBusy(at);
    setError(null);
    try {
      const result = await action();
      if (result.signInUrl) {
        setSigningIn({ name, url: result.signInUrl });
        pendingSignIn.current = name;
        openLink(result.signInUrl);
        try {
          keep(await apiRef.current.finishSignIn(name));
        } finally {
          pendingSignIn.current = "";
          setSigningIn(null);
        }
      } else {
        keep(result);
      }
      setTokenFor("");
      await refresh();
      return true;
    } catch (err) {
      setError({ at, text: message(err) });
      return false;
    } finally {
      setBusy("");
    }
  };

  const problemAt = (at: string): ReactNode =>
    error?.at === at ? (
      <p className="connection-note is-error" role="alert">
        {error.text}
      </p>
    ) : null;

  const signInNotice = (name: string): ReactNode =>
    signingIn?.name === name ? (
      <div className="connection-note" role="status">
        <p>Finish signing in on the page that opened. This card updates when you are done.</p>
        <div className="extension-actions">
          <button type="button" className="btn-quiet" onClick={() => openLink(signingIn.url)}>
            Open the page again
          </button>
          <button type="button" className="btn-quiet" onClick={() => void api.cancelSignIn(name).catch(() => undefined)}>
            Cancel
          </button>
        </div>
      </div>
    ) : null;

  const connect = (service: AvailableConnection): void => {
    if (service.auth === "token" && !service.tokenFrom) {
      setTokenFor(service.name);
      return;
    }
    void run(service.name, service.name, () => api.add({ catalog: service.name }));
  };

  const signInAgain = (item: ConnectionSummary): void => {
    if (item.auth === "token") setTokenFor(item.name);
    else void run(item.name, item.name, () => api.signIn(item.name));
  };

  if (!data) {
    return (
      <ul className="memory-list" aria-label="connections list">
        <li className="empty-hint">{error ? error.text : "Reading…"}</li>
      </ul>
    );
  }

  return (
    <>
      <ul className="memory-list" aria-label="connections list">
        {data.connections.map((item) => {
          const known = details[item.name];
          const isBusy = busy === item.name;
          return (
            <li key={item.name} className="memory-card extension-card">
              <div className="memory-card-top">
                <span className="extension-name">{item.title}</span>
                <span className="extension-tag" title={visibleText(item.where)}>
                  {item.kind !== "web" ? <Monitor size={11} aria-label="On this computer" /> : null} {place(item)}
                </span>
              </div>
              {signInNotice(item.name)}
              {known && needsReview(known) && !known.error ? (
                <ReviewForm
                  key={known.tools.map((tool) => tool.digest).join()}
                  details={known}
                  busy={isBusy}
                  onSave={(reads) =>
                    void run(item.name, item.name, () =>
                      api.review(
                        item.name,
                        Object.fromEntries(known.tools.map((tool) => [tool.name, tool.digest])),
                        reads,
                      ),
                    )
                  }
                />
              ) : known ? (
                <Rules details={known} />
              ) : null}
              {tokenFor === item.name ? (
                <TokenForm
                  title={item.title}
                  help={item.tokenHelp}
                  busy={isBusy}
                  submitLabel="Replace token"
                  onSubmit={(token) => void run(item.name, item.name, () => api.signIn(item.name, token))}
                  onCancel={() => setTokenFor("")}
                />
              ) : editing?.name === item.name ? (
                <form
                  className="connection-form"
                  aria-label={`Edit ${item.title}`}
                  onSubmit={(event) => {
                    event.preventDefault();
                    void run(item.name, item.name, () => api.review(item.name, {}, lines(editing.reads))).then((ok) => {
                      if (ok) setEditing(null);
                    });
                  }}
                >
                  <ReadCommandsField
                    value={editing.reads}
                    onChange={(reads) => setEditing({ name: item.name, reads })}
                  />
                  <div className="extension-actions">
                    <button type="button" className="btn-quiet" onClick={() => setEditing(null)}>
                      Cancel
                    </button>
                    <button type="submit" className="btn-primary" disabled={isBusy}>
                      Save
                    </button>
                  </div>
                </form>
              ) : removing === item.name ? (
                <div className="extension-actions" role="group" aria-label={`Remove ${item.title}?`}>
                  <span className="extension-meta">
                    {item.kind === "program" ? "Remove it? The program stays."
                      : item.name === "github"
                        ? "Remove it and sign out? Open PR will ask you to sign in again."
                        : "Remove it and its sign-in?"}
                  </span>
                  <button type="button" className="btn-quiet" onClick={() => setRemoving("")}>
                    Keep
                  </button>
                  <button
                    type="button"
                    className="btn-quiet is-danger"
                    disabled={isBusy}
                    onClick={() =>
                      void run(item.name, item.name, () => api.remove(item.name)).then(() => {
                        setRemoving("");
                        setDetails(({ [item.name]: _gone, ...rest }) => rest);
                      })
                    }
                  >
                    Remove
                  </button>
                </div>
              ) : signingIn?.name === item.name ? null : (
                <div className="extension-actions">
                  <button type="button" className="btn-quiet is-danger" onClick={() => setRemoving(item.name)}>
                    Remove
                  </button>
                  {item.kind === "program" ? (
                    <button
                      type="button"
                      className="btn-quiet"
                      onClick={() => setEditing({ name: item.name, reads: item.readCommands.join("\n") })}
                    >
                      Edit
                    </button>
                  ) : null}
                  {item.auth !== "none" ? (
                    <button type="button" className="btn-quiet" disabled={isBusy} onClick={() => signInAgain(item)}>
                      Sign in again
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="btn-secondary extension-use"
                    aria-label={`Check ${item.title}`}
                    disabled={isBusy}
                    onClick={() => void run(item.name, item.name, () => api.test(item.name))}
                  >
                    {isBusy ? "Checking…" : "Check"}
                  </button>
                </div>
              )}
              {problemAt(item.name)}
            </li>
          );
        })}
        {data.available.map((item) => (
          <li key={item.name} className="memory-card extension-card is-available">
            <div className="memory-card-top">
              <span className="extension-name">{item.title}</span>
              {tokenFor === item.name ? null : (
                <button
                  type="button"
                  className="btn-primary extension-use"
                  aria-label={`Connect ${item.title}`}
                  disabled={busy === item.name}
                  onClick={() => connect(item)}
                >
                  {busy === item.name ? "Connecting…" : "Connect"}
                </button>
              )}
            </div>
            <p className="extension-desc">{item.summary}</p>
            {item.tokenFrom && tokenFor !== item.name ? (
              <div className="extension-actions">
                <span className="extension-meta">Uses the token already on this computer</span>
                <button type="button" className="composer-link" onClick={() => setTokenFor(item.name)}>
                  Use another
                </button>
                {item.tokenFrom === "store" ? (
                  <button
                    type="button"
                    className="composer-link"
                    onClick={() => void run(item.name, item.name, () => api.signOut(item.name))}
                  >
                    Sign out
                  </button>
                ) : null}
              </div>
            ) : null}
            {signInNotice(item.name)}
            {tokenFor === item.name ? (
              <TokenForm
                title={item.title}
                help={item.tokenHelp}
                busy={busy === item.name}
                submitLabel="Connect"
                onSubmit={(token) => void run(item.name, item.name, () => api.add({ catalog: item.name, token }))}
                onCancel={() => setTokenFor("")}
              />
            ) : null}
            {problemAt(item.name)}
          </li>
        ))}
        <li>
          {adding ? (
            <>
              {signingIn && busy === "+" ? (
                signInNotice(signingIn.name)
              ) : (
                <OtherServerForm
                  busy={busy === "+"}
                  onAdd={(connection) =>
                    void run("+", connection.name ?? "", () => api.add(connection)).then((ok) => {
                      if (ok) setAdding(false);
                    })
                  }
                  onCancel={() => setAdding(false)}
                />
              )}
              {problemAt("+")}
            </>
          ) : (
            <button type="button" className="btn-quiet connection-add" onClick={() => setAdding(true)}>
              <Plus size={14} aria-hidden="true" /> Connect something else
            </button>
          )}
        </li>
      </ul>
      <p className="extension-foot">
        <Plug size={12} aria-hidden="true" /> Agents use these from their next message. They ask you before each change.
      </p>
    </>
  );
}
