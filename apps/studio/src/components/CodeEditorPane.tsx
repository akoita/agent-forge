import { useEffect, useRef, type ReactNode } from "react";
import * as monaco from "monaco-editor";
import { ensureMonacoWorkers } from "../monacoWorkers";
import { followMonacoTheme } from "../theme/monacoTheme";
import type { AgentLineMark } from "../state/attribution";
import type { DiagnosticSeverity, EditorDiagnostic } from "../types/workspace";
import { agentLineClass, agentLineHover, SHOW_RECEIPT_COMMAND } from "../utils/agentLines";
import type { AgentActionId, EditorTarget, InlineDiff } from "../utils/inlineEdit";
import { installAgentActions, installReviewKeys, useInlineEditor, type InlineZone } from "./editorAgent";

export interface EditorRendererProps {
  path: string;
  value: string;
  language: string;
  diagnostics: EditorDiagnostic[];
  focusLine: number | null;
  onChange: (nextValue: string) => void;
  onSave: () => void;
}

export type EditorRenderer = (props: EditorRendererProps) => ReactNode;

interface CodeEditorPaneProps {
  path: string | null;
  value: string;
  language: string;
  diagnostics: EditorDiagnostic[];
  focusLine: number | null;
  onChange: (nextValue: string) => void;
  onSave: () => void;
  editorRenderer?: EditorRenderer;
  /** Called as the editor scrolls, with 0 at the top and 1 at the bottom. */
  onScrollRatio?: (ratio: number) => void;
  /** Lines the agent wrote, marked in the gutter. */
  agentLines?: AgentLineMark[];
  /** Show a turn's receipt, from a gutter mark's hover. */
  onShowReceipt?: (turn: number) => void;
  /** The selected text and its 1-based lines, or `null` when nothing is selected. */
  onSelectionChange?: (selection: { line: number; endLine: number; text: string } | null) => void;
  /** Runs an agent action from the context menu or its shortcut; absent hides the actions. */
  onAgentAction?: (action: AgentActionId, target: EditorTarget) => void;
  /** The inline edit box or review bar, drawn between lines. */
  inlineZone?: InlineZone | null;
  /** The inline edit's result, drawn in place. */
  inlineDiff?: InlineDiff | null;
  onInlineAccept?: () => void;
  onInlineReject?: () => void;
}

const NO_MARKS: AgentLineMark[] = [];

function mapSeverity(severity: DiagnosticSeverity): monaco.MarkerSeverity {
  if (severity === "error") {
    return monaco.MarkerSeverity.Error;
  }
  if (severity === "warning") {
    return monaco.MarkerSeverity.Warning;
  }
  return monaco.MarkerSeverity.Info;
}

export function CodeEditorPane({
  path,
  value,
  language,
  diagnostics,
  focusLine,
  onChange,
  onSave,
  editorRenderer,
  onScrollRatio,
  agentLines = NO_MARKS,
  onShowReceipt,
  onSelectionChange,
  onAgentAction,
  inlineZone = null,
  inlineDiff = null,
  onInlineAccept,
  onInlineReject,
}: CodeEditorPaneProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const editorRef = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
  const suppressingRef = useRef(false);
  const onChangeRef = useRef(onChange);
  const onSaveRef = useRef(onSave);
  const onScrollRatioRef = useRef(onScrollRatio);
  const onShowReceiptRef = useRef(onShowReceipt);
  const onSelectionChangeRef = useRef(onSelectionChange);
  const marksRef = useRef<monaco.editor.IEditorDecorationsCollection | null>(null);
  const onAgentActionRef = useRef(onAgentAction);
  const inlineKeysRef = useRef({ accept: onInlineAccept, reject: onInlineReject });
  const reviewKeyRef = useRef<monaco.editor.IContextKey<boolean> | null>(null);
  const pathRef = useRef(path);
  onAgentActionRef.current = onAgentAction;
  inlineKeysRef.current = { accept: onInlineAccept, reject: onInlineReject };
  pathRef.current = path;
  const hasAgentActions = Boolean(onAgentAction);

  onChangeRef.current = onChange;
  onSaveRef.current = onSave;
  onScrollRatioRef.current = onScrollRatio;
  onShowReceiptRef.current = onShowReceipt;
  onSelectionChangeRef.current = onSelectionChange;

  useEffect(() => {
    if (editorRenderer || !containerRef.current || path === null) {
      return;
    }
    ensureMonacoWorkers();
    const editor = monaco.editor.create(containerRef.current, {
      value,
      language,
      theme: followMonacoTheme(),
      automaticLayout: true,
      minimap: { enabled: false },
      fontSize: 13,
      tabSize: 2,
    });
    editorRef.current = editor;

    const changeSub = editor.onDidChangeModelContent(() => {
      if (!suppressingRef.current) {
        onChangeRef.current(editor.getValue());
      }
    });
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      onSaveRef.current();
    });
    marksRef.current = editor.createDecorationsCollection?.() ?? null;
    // The hover's receipt link runs this; only that command is trusted.
    const receiptCommand = monaco.editor.registerCommand?.(SHOW_RECEIPT_COMMAND, (_accessor, turn: unknown) => {
      if (typeof turn === "number") onShowReceiptRef.current?.(turn);
    });
    const selectionSub = editor.onDidChangeCursorSelection?.(() => {
      const selection = editor.getSelection();
      const model = editor.getModel();
      if (!selection || !model || selection.isEmpty()) {
        onSelectionChangeRef.current?.(null);
        return;
      }
      // A selection that ends at column 1 does not take in that last line.
      const endLine =
        selection.endColumn === 1 && selection.endLineNumber > selection.startLineNumber
          ? selection.endLineNumber - 1
          : selection.endLineNumber;
      onSelectionChangeRef.current?.({
        line: selection.startLineNumber,
        endLine,
        text: model.getValueInRange(selection),
      });
    });
    reviewKeyRef.current = installReviewKeys(
      editor,
      () => inlineKeysRef.current.accept?.(),
      () => inlineKeysRef.current.reject?.(),
    );
    const scrollSub = editor.onDidScrollChange?.((event) => {
      const range = event.scrollHeight - editor.getLayoutInfo().height;
      onScrollRatioRef.current?.(range > 0 ? event.scrollTop / range : 0);
    });

    return () => {
      scrollSub?.dispose();
      selectionSub?.dispose();
      onSelectionChangeRef.current?.(null);
      receiptCommand?.dispose();
      marksRef.current = null;
      changeSub.dispose();
      editor.dispose();
      editorRef.current = null;
    };
  }, [editorRenderer, path !== null]);

  useEffect(() => {
    const editor = editorRef.current;
    if (editorRenderer || !editor || !hasAgentActions) return;
    const actions = installAgentActions(
      editor,
      (action, target) => onAgentActionRef.current?.(action, target),
      () => pathRef.current,
    );
    return () => actions.forEach((a) => a.dispose());
  }, [editorRenderer, hasAgentActions, path !== null]);

  const inlinePortal = useInlineEditor(editorRef, editorRenderer ? null : inlineZone, inlineDiff, reviewKeyRef);

  useEffect(() => {
    const editor = editorRef.current;
    if (editorRenderer || !editor || path === null) {
      return;
    }
    const model = editor.getModel();
    if (!model) {
      return;
    }
    if (model.getLanguageId() !== language) {
      monaco.editor.setModelLanguage(model, language);
    }
    if (editor.getValue() !== value) {
      suppressingRef.current = true;
      editor.setValue(value);
      suppressingRef.current = false;
    }
  }, [editorRenderer, path, value, language]);

  useEffect(() => {
    const editor = editorRef.current;
    if (editorRenderer || !editor || path === null) {
      return;
    }
    const model = editor.getModel();
    if (!model) {
      return;
    }
    const markers: monaco.editor.IMarkerData[] = diagnostics.map((diag) => ({
      severity: mapSeverity(diag.severity),
      message: diag.message,
      source: diag.source ?? "agent-forge",
      startLineNumber: Math.max(1, diag.line),
      startColumn: Math.max(1, diag.column ?? 1),
      endLineNumber: Math.max(1, diag.endLine ?? diag.line),
      endColumn: Math.max(1, diag.endColumn ?? 120),
    }));
    monaco.editor.setModelMarkers(model, "agent-forge", markers);
  }, [editorRenderer, path, diagnostics]);

  useEffect(() => {
    const editor = editorRef.current;
    const marks = marksRef.current;
    if (editorRenderer || !editor || !marks || path === null) {
      return;
    }
    editor.updateOptions({ glyphMargin: agentLines.length > 0 });
    marks.set(
      agentLines.map((mark) => ({
        range: new monaco.Range(mark.start, 1, mark.end, 1),
        options: {
          isWholeLine: true,
          glyphMarginClassName: agentLineClass(mark),
          glyphMarginHoverMessage: {
            value: agentLineHover(mark),
            isTrusted: { enabledCommands: [SHOW_RECEIPT_COMMAND] },
          },
          stickiness: monaco.editor.TrackedRangeStickiness.NeverGrowsWhenTypingAtEdges,
        },
      })),
    );
  }, [editorRenderer, path, value, agentLines]);

  useEffect(() => {
    const editor = editorRef.current;
    if (editorRenderer || !editor || focusLine === null) {
      return;
    }
    editor.revealLineInCenter(focusLine);
    editor.setPosition({ lineNumber: focusLine, column: 1 });
    editor.focus();
  }, [editorRenderer, focusLine]);

  if (path === null) {
    return (
      <div className="editor-empty">
        <p>Select a file in the Explorer or press Ctrl+P to open a workspace file.</p>
      </div>
    );
  }

  if (editorRenderer) {
    return (
      <div className="editor-host">
        {editorRenderer({ path, value, language, diagnostics, focusLine, onChange, onSave })}
      </div>
    );
  }

  return (
    <div ref={containerRef} className="editor-host" data-testid="monaco-container">
      {inlinePortal}
    </div>
  );
}
