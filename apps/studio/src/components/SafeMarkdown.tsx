import { memo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { classifyMarkdownUrl } from "../utils/markdownLinks";
import { CodeBlock } from "./MarkdownPreview";

interface SafeMarkdownProps {
  text: string;
  /** Open a workspace file that a relative link in the message points to. */
  onOpenFile?: (workspacePath: string) => void;
}

const REMARK_PLUGINS = [remarkGfm];

/**
 * Render an agent message as GitHub Flavored Markdown: tables, nested lists,
 * task lists, strikethrough and fenced code with a Copy button.
 *
 * Raw HTML is dropped, never injected. Only http(s) and mailto links leave
 * Studio; workspace-relative links open the file; anything else renders as
 * plain text. Images are never fetched, so a message cannot track the reader.
 */
export const SafeMarkdown = memo(function SafeMarkdown({ text, onOpenFile }: SafeMarkdownProps) {
  const components: Components = {
    pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
    a: ({ href, children }) => {
      const target = classifyMarkdownUrl("", href ?? "");
      if (target.kind === "external") {
        return (
          <a href={href} target="_blank" rel="noopener noreferrer" className="md-link">
            {children}
          </a>
        );
      }
      if (target.kind === "workspace" && onOpenFile) {
        return (
          <a
            href={href}
            className="md-link"
            title={`Open ${target.path}`}
            onClick={(event) => {
              event.preventDefault();
              // Keep a leading "/" so the app can strip an absolute workspace root.
              onOpenFile(href?.startsWith("/") ? `/${target.path}` : target.path);
            }}
          >
            {children}
          </a>
        );
      }
      return <span className="md-link-blocked">{children}</span>;
    },
    img: ({ alt }) => <span className="md-image-remote">[image: {alt || "image"}]</span>,
  };

  return (
    <div className="safe-markdown markdown-body">
      <Markdown remarkPlugins={REMARK_PLUGINS} components={components} skipHtml>
        {text}
      </Markdown>
    </div>
  );
});
