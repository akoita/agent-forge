import * as monaco from "monaco-editor";
import { useEffect, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import type { AgentActionId, EditorTarget, InlineDiff } from "../utils/inlineEdit";

/** Context key that is true while an inline diff waits for accept or reject. */
const REVIEW_KEY = "agentForgeInlineReview";

interface ActionSpec {
  id: AgentActionId;
  label: string;
  keybindings?: number[];
  order: number;
  needsSelection: boolean;
}

/** The agent's entries in the editor's context menu, with their shortcuts. */
export const AGENT_ACTIONS: ActionSpec[] = [
  {
    id: "inlineEdit",
    label: "Agent: Edit inline…",
    keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyI],
    order: 1,
    needsSelection: false,
  },
  {
    id: "ask",
    label: "Agent: Ask about the selection",
    keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyL],
    order: 2,
    needsSelection: true,
  },
  { id: "explain", label: "Agent: Explain this", order: 3, needsSelection: true },
  { id: "fix", label: "Agent: Fix this", order: 4, needsSelection: true },
  { id: "test", label: "Agent: Write a test for this", order: 5, needsSelection: true },
];

/** The selection, or the cursor's line when nothing is selected. */
export function editorTarget(editor: monaco.editor.ICodeEditor, path: string): EditorTarget | null {
  const model = editor.getModel();
  const selection = editor.getSelection();
  if (!model || !selection) return null;
  if (selection.isEmpty()) {
    const line = selection.startLineNumber;
    return { path, line, endLine: line, text: model.getLineContent(line), empty: true };
  }
  const endLine =
    selection.endColumn === 1 && selection.endLineNumber > selection.startLineNumber
      ? selection.endLineNumber - 1
      : selection.endLineNumber;
  return {
    path,
    line: selection.startLineNumber,
    endLine,
    text: model.getValueInRange(selection),
    empty: false,
  };
}

/** Add the agent actions to the editor; they call `run` with the current target. */
export function installAgentActions(
  editor: monaco.editor.IStandaloneCodeEditor,
  run: (action: AgentActionId, target: EditorTarget) => void,
  currentPath: () => string | null,
): monaco.IDisposable[] {
  return AGENT_ACTIONS.map((spec) =>
    editor.addAction({
      id: `agentforge.${spec.id}`,
      label: spec.label,
      keybindings: spec.keybindings,
      precondition: spec.needsSelection ? "editorHasSelection" : undefined,
      contextMenuGroupId: "0_agent",
      contextMenuOrder: spec.order,
      run: (ed) => {
        const path = currentPath();
        const target = path ? editorTarget(ed, path) : null;
        if (target) run(spec.id, target);
      },
    }),
  );
}

/** Accept and reject an inline diff with Ctrl/Cmd+Enter and Ctrl/Cmd+Backspace. */
export function installReviewKeys(
  editor: monaco.editor.IStandaloneCodeEditor,
  accept: () => void,
  reject: () => void,
): monaco.editor.IContextKey<boolean> | null {
  const key = editor.createContextKey?.(REVIEW_KEY, false) ?? null;
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, accept, REVIEW_KEY);
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Backspace, reject, REVIEW_KEY);
  return key;
}

export interface InlineZone {
  /** The line the zone opens next to. */
  line: number;
  /** Open the zone above or below `line`. */
  placement: "above" | "below";
  heightInPx: number;
  content: ReactNode;
}

/**
 * Draw the inline edit in the editor: one zone with React content (the
 * instruction box or the review bar), and the diff as green added lines and
 * red removed lines.
 */
export function useInlineEditor(
  editorRef: RefObject<monaco.editor.IStandaloneCodeEditor | null>,
  zone: InlineZone | null,
  diff: InlineDiff | null,
  reviewKey: RefObject<monaco.editor.IContextKey<boolean> | null>,
): ReactNode {
  const [host, setHost] = useState<HTMLElement | null>(null);
  const anchor = zone?.line ?? null;
  const placement = zone?.placement ?? "above";
  const height = zone?.heightInPx ?? 0;

  useEffect(() => {
    const editor = editorRef.current;
    if (!editor || anchor === null) return;
    const lineCount = editor.getModel()?.getLineCount() ?? 1;
    const line = Math.max(1, Math.min(anchor, lineCount));
    const below = placement === "below";
    const afterLine = below ? line : line - 1;
    // The zone makes room between lines. Monaco hides zones from assistive
    // tech, so the content goes in a content widget drawn over the zone.
    const spacer = document.createElement("div");
    let zoneId = "";
    editor.changeViewZones((acc) => {
      zoneId = acc.addZone({
        afterLineNumber: afterLine,
        heightInPx: height,
        domNode: spacer,
        suppressMouseDown: true,
      });
    });
    const node = document.createElement("div");
    node.className = "inline-zone";
    const sizeToEditor = () => {
      const layout = editor.getLayoutInfo();
      node.style.width = `${Math.max(240, layout.contentWidth - layout.verticalScrollbarWidth - 24)}px`;
    };
    sizeToEditor();
    const layoutSub = editor.onDidLayoutChange?.(sizeToEditor);
    const widget: monaco.editor.IContentWidget = {
      getId: () => "agentforge.inlineEdit",
      getDomNode: () => node,
      getPosition: () => ({
        position: { lineNumber: line, column: 1 },
        preference: [
          below
            ? monaco.editor.ContentWidgetPositionPreference.BELOW
            : monaco.editor.ContentWidgetPositionPreference.ABOVE,
        ],
      }),
    };
    editor.addContentWidget(widget);
    setHost(node);
    return () => {
      setHost(null);
      layoutSub?.dispose();
      editor.removeContentWidget(widget);
      editor.changeViewZones((acc) => acc.removeZone(zoneId));
    };
  }, [editorRef, anchor, placement, height]);

  useEffect(() => {
    const editor = editorRef.current;
    if (!editor || !diff) return;
    reviewKey.current?.set(true);
    const added = editor.createDecorationsCollection(
      diff.added.map((line) => ({
        range: new monaco.Range(line, 1, line, 1),
        options: {
          isWholeLine: true,
          className: "inline-added-line",
          linesDecorationsClassName: "inline-added-gutter",
        },
      })),
    );
    const ids: string[] = [];
    const lineHeight = editor.getOption?.(monaco.editor.EditorOption.lineHeight) ?? 19;
    const fontFamily = editor.getOption?.(monaco.editor.EditorOption.fontInfo)?.fontFamily ?? "monospace";
    editor.changeViewZones((acc) => {
      for (const block of diff.removed) {
        const node = document.createElement("div");
        node.className = "inline-removed";
        for (const text of block.lines) {
          const row = document.createElement("div");
          row.className = "inline-removed-line";
          row.style.height = `${lineHeight}px`;
          row.style.lineHeight = `${lineHeight}px`;
          row.style.fontFamily = fontFamily;
          row.textContent = text || " ";
          node.appendChild(row);
        }
        ids.push(acc.addZone({ afterLineNumber: block.afterLine, heightInLines: block.lines.length, domNode: node }));
      }
    });
    const first = Math.min(...diff.added, ...diff.removed.map((b) => b.afterLine + 1));
    if (Number.isFinite(first)) editor.revealLineInCenterIfOutsideViewport(first);
    editor.focus();
    return () => {
      reviewKey.current?.set(false);
      added.clear();
      editor.changeViewZones((acc) => ids.forEach((id) => acc.removeZone(id)));
    };
  }, [editorRef, diff, reviewKey]);

  return host && zone ? createPortal(zone.content, host) : null;
}
