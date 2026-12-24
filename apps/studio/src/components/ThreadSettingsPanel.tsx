import { useEffect, useRef, useState } from "react";
import type { OnReady, ThreadNetwork, ThreadSettings } from "../types/workspace";
import type { ThreadSettingsPart } from "./ThreadSettingsLink";

interface ThreadSettingsPanelProps {
  settings: ThreadSettings | null;
  modelLabel: string;
  onSave: (verifyCommand: string | null, onReady: OnReady, network?: ThreadNetwork) => Promise<void> | void;
  onClose: () => void;
  /** Bring this part into view, with the keyboard on it. A new request object asks again. */
  show?: { part?: ThreadSettingsPart } | null;
}

const NETWORK_CHOICES: { value: ThreadNetwork; label: string; hint: string }[] = [
  {
    value: "off",
    label: "No network",
    hint: "Threads build from what is already on this machine, such as your Maven repository, read-only.",
  },
  {
    value: "registries",
    label: "Package registries only",
    hint: "Threads can download dependencies from the package registries of this project, read-only, through the sandbox proxy. Nothing else is reachable.",
  },
];

const ON_READY_CHOICES: { value: OnReady; label: string; hint: string }[] = [
  { value: "ask", label: "Ask me", hint: "Finished threads wait, committed on their branch, until you apply them, merge or open a PR." },
  { value: "apply", label: "Apply as they finish", hint: "Work that passed its check is added to your files as uncommitted edits, and you can undo it. Unchecked work waits for you." },
  { value: "merge", label: "Merge into my branch", hint: "A finished thread merges with git, unless your own uncommitted changes overlap it." },
  { value: "pull_request", label: "Open a pull request", hint: "A finished thread's branch is pushed and a pull request opens. Your checkout is not touched." },
];

/** The settings all threads of a folder share, with one Save for all of them. */
export function ThreadSettingsPanel({ settings, modelLabel, onSave, onClose, show }: ThreadSettingsPanelProps) {
  const savedCheck = settings?.verify_command ?? settings?.configured_verify_command ?? "";
  const savedOnReady = settings?.on_ready ?? "ask";
  const savedNetwork = settings?.network ?? "off";
  const [value, setValue] = useState(savedCheck);
  const configured = settings?.configured_verify_command ?? "";
  const [onReady, setOnReady] = useState<OnReady>(savedOnReady);
  const [network, setNetwork] = useState<ThreadNetwork>(savedNetwork);
  const changed = value.trim() !== savedCheck || onReady !== savedOnReady || network !== savedNetwork;
  const networkRef = useRef<HTMLFieldSetElement>(null);
  useEffect(() => {
    if (show?.part !== "network") return;
    networkRef.current?.scrollIntoView?.({ block: "center" });
    networkRef.current?.querySelector<HTMLInputElement>("input:checked")?.focus({ preventScroll: true });
  }, [show]);
  return (
    <form
      className="thread-settings"
      aria-label="Thread settings"
      onSubmit={(ev) => {
        ev.preventDefault();
        void onSave(value.trim() === configured ? null : value.trim(), onReady, network);
        onClose();
      }}
    >
      <label htmlFor="thread-check-command">Check each thread with</label>
      <input
        id="thread-check-command"
        className="super-input"
        placeholder="Command, for example pytest -q"
        value={value}
        onChange={(ev) => setValue(ev.target.value)}
      />
      <p className="super-muted">
        {value.trim()
          ? "A thread is ready only when this passes. It runs in a fresh copy of the repo."
          : "No check: threads arrive unchecked and you review each diff yourself."}
        {configured ? ` Config default: ${configured}.` : ""}
      </p>
      <fieldset className="thread-settings-choice">
        <legend>When a thread is done</legend>
        {ON_READY_CHOICES.map((choice) => (
          <label key={choice.value} className="thread-settings-toggle">
            <input
              type="radio"
              name="thread-on-ready"
              value={choice.value}
              checked={onReady === choice.value}
              onChange={() => setOnReady(choice.value)}
            />
            {choice.label}
          </label>
        ))}
      </fieldset>
      <p className="super-muted">
        {ON_READY_CHOICES.find((c) => c.value === onReady)?.hint} Each thread commits its work on its own
        branch first, without asking. This choice is kept for this folder.
      </p>
      <fieldset className="thread-settings-choice" ref={networkRef}>
        <legend>Thread network</legend>
        {NETWORK_CHOICES.map((choice) => (
          <label key={choice.value} className="thread-settings-toggle">
            <input
              type="radio"
              name="thread-network"
              value={choice.value}
              checked={network === choice.value}
              onChange={() => setNetwork(choice.value)}
            />
            {choice.label}
          </label>
        ))}
      </fieldset>
      <p className="super-muted">
        {NETWORK_CHOICES.find((c) => c.value === network)?.hint} Threads stay sandboxed either way.
      </p>
      <p className="super-muted">Threads use this chat's model{modelLabel ? ` (${modelLabel})` : ""}.</p>
      <div className="thread-settings-save">
        <button type="submit" className="super-btn super-btn-primary">
          Save
        </button>
        <span className="super-muted">
          {changed
            ? "Not saved yet. Saving keeps everything above for this folder."
            : "Kept for this folder. A thread that already ran uses a new network when it runs again."}
        </span>
      </div>
    </form>
  );
}
