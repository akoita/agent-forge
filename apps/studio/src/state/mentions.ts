import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MentionProvider } from "../components/PromptComposer";
import type { TimelineEntry } from "../hooks/useAcpSession";
import type { ChangedFile, TurnReceipt } from "../types/acp";
import type { EditorDiagnostic, WorkspaceSymbol, WorkspaceTransport } from "../types/workspace";
import { contextCandidates } from "../utils/mentions";

/** The editor's current selection, in 1-based lines. */
export interface EditorSelection {
  path: string;
  line: number;
  endLine: number;
  text: string;
}

export interface MentionsOptions {
  client: WorkspaceTransport;
  diagnostics: EditorDiagnostic[];
  changes: ChangedFile[];
  timeline: TimelineEntry[];
  /** False while a turn runs; symbols are reloaded after it ends. */
  idle: boolean;
}

/** Receipts in the timeline with the turn each belongs to. */
export function timelineReceipts(timeline: TimelineEntry[]): { turn: number; receipt: TurnReceipt }[] {
  const out: { turn: number; receipt: TurnReceipt }[] = [];
  let turn = 0;
  for (const entry of timeline) {
    if (entry.kind === "user") turn += 1;
    if (entry.kind === "receipt") out.push({ turn, receipt: entry.receipt });
  }
  return out;
}

/**
 * Everything the @ picker can attach besides files (#342). The selection and
 * the terminal are read through refs, so typing in the editor or terminal
 * does not re-render Studio.
 */
export function useMentions({ client, diagnostics, changes, timeline, idle }: MentionsOptions) {
  const selectionRef = useRef<EditorSelection | null>(null);
  const terminalRef = useRef<(() => string) | null>(null);
  const [symbols, setSymbols] = useState<WorkspaceSymbol[]>([]);
  const symbolsStale = useRef(true);
  const inputRef = useRef({ diagnostics, changes, timeline });
  inputRef.current = { diagnostics, changes, timeline };

  // A turn may add or remove definitions.
  useEffect(() => {
    if (idle) symbolsStale.current = true;
  }, [idle]);

  const loadSymbols = useCallback(() => {
    if (!symbolsStale.current || !client.listSymbols) return;
    symbolsStale.current = false;
    client
      .listSymbols()
      .then((res) => setSymbols(res.symbols))
      .catch(() => {
        // The picker still offers files; try again next time it opens.
        symbolsStale.current = true;
      });
  }, [client]);

  const setSelection = useCallback((selection: EditorSelection | null) => {
    selectionRef.current = selection;
  }, []);
  const setTerminalReader = useCallback((reader: (() => string) | null) => {
    terminalRef.current = reader;
  }, []);
  const resetSymbols = useCallback(() => {
    symbolsStale.current = true;
    setSymbols([]);
  }, []);

  const provider = useMemo<MentionProvider>(
    () => ({
      context: () => {
        const { diagnostics: diags, changes: changed, timeline: entries } = inputRef.current;
        return contextCandidates({
          selection: selectionRef.current,
          terminalText: terminalRef.current?.() ?? "",
          diagnostics: diags,
          changes: changed,
          receipts: timelineReceipts(entries),
        });
      },
      symbols,
      loadSymbols,
    }),
    [loadSymbols, symbols],
  );

  return { provider, setSelection, setTerminalReader, resetSymbols };
}
