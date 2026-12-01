import {
  Children,
  isValidElement,
  useEffect,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { classifyMarkdownUrl, slugifyHeading } from "../utils/markdownLinks";

interface MarkdownPreviewProps {
  /** Workspace-relative path of the file, used to resolve relative links and images. */
  path: string;
  source: string;
  /** URL that loads a workspace image, or undefined when the transport cannot serve images. */
  imageUrl?: (workspacePath: string) => string;
  /** Open a workspace file that a relative link points to. */
  onOpenFile: (workspacePath: string) => void;
  /** Scroll position to mirror, from 0 (top) to 1 (bottom), as the editor scrolls. */
  scrollRatio?: number | null;
}

const ID_PREFIX = "user-content-";
const REMARK_PLUGINS = [remarkGfm];

export function nodeText(node: ReactNode): string {
  let text = "";
  Children.forEach(node, (child) => {
    if (typeof child === "string" || typeof child === "number") {
      text += String(child);
    } else if (isValidElement<{ children?: ReactNode }>(child)) {
      text += nodeText(child.props.children);
    }
  });
  return text;
}

/** A fenced code block with a hover Copy button. */
export function CodeBlock({ children }: { children?: ReactNode }) {
  const [copied, setCopied] = useState(false);
  const text = nodeText(children).replace(/\n$/, "");
  return (
    <div className="md-pre-wrap">
      <pre className="md-code-block">{children}</pre>
      <button
        type="button"
        className="md-copy"
        aria-label="Copy code"
        onClick={() => {
          void navigator.clipboard?.writeText(text).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          });
        }}
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

/**
 * Render a workspace Markdown file (GitHub Flavored Markdown) as React elements.
 *
 * Raw HTML in the source is dropped, never injected. Links to other workspace
 * files open them in Studio, `#fragment` links scroll the preview, and only
 * http(s) and mailto links leave Studio. Relative images load through the
 * bridge; remote images are not fetched, which keeps the strict CSP and stops
 * a README from tracking who opens it.
 */
export function MarkdownPreview({
  path,
  source,
  imageUrl,
  onOpenFile,
  scrollRatio,
}: MarkdownPreviewProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || scrollRatio === null || scrollRatio === undefined) {
      return;
    }
    el.scrollTop = scrollRatio * Math.max(0, el.scrollHeight - el.clientHeight);
  }, [scrollRatio]);

  const scrollToFragment = (fragment: string): void => {
    const id = fragment.startsWith(ID_PREFIX) ? fragment : ID_PREFIX + fragment;
    const target = containerRef.current?.querySelector(`[id="${CSS.escape(id)}"]`);
    target?.scrollIntoView({ block: "start" });
  };

  // Heading ids are numbered per render so duplicates get -1, -2 like GitHub.
  const seenSlugs = new Map<string, number>();
  const heading = (Tag: "h1" | "h2" | "h3" | "h4" | "h5" | "h6") =>
    function Heading({ children }: { children?: ReactNode }) {
      const slug = slugifyHeading(nodeText(children));
      const count = seenSlugs.get(slug) ?? 0;
      seenSlugs.set(slug, count + 1);
      const id = ID_PREFIX + (count === 0 ? slug : `${slug}-${count}`);
      return <Tag id={id}>{children}</Tag>;
    };

  const components: Components = {
    h1: heading("h1"),
    h2: heading("h2"),
    h3: heading("h3"),
    h4: heading("h4"),
    h5: heading("h5"),
    h6: heading("h6"),
    pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
    a: ({ href, children, id }) => {
      const target = classifyMarkdownUrl(path, href ?? "");
      if (target.kind === "external") {
        return (
          <a id={id} href={target.href} target="_blank" rel="noopener noreferrer">
            {children}
          </a>
        );
      }
      if (target.kind === "anchor" || target.kind === "workspace") {
        const onClick = (event: MouseEvent<HTMLAnchorElement>): void => {
          event.preventDefault();
          if (target.kind === "anchor") {
            scrollToFragment(target.fragment);
          } else {
            onOpenFile(target.path);
          }
        };
        return (
          <a
            id={id}
            href={href}
            onClick={onClick}
            title={target.kind === "workspace" ? `Open ${target.path}` : undefined}
          >
            {children}
          </a>
        );
      }
      return <span className="md-link-blocked">{children}</span>;
    },
    img: ({ src, alt, title }) => {
      const raw = typeof src === "string" ? src : "";
      if (/^data:image\/[a-z0-9.+-]+[;,]/i.test(raw)) {
        return <img src={raw} alt={alt ?? ""} title={title} />;
      }
      const target = classifyMarkdownUrl(path, raw);
      if (target.kind === "workspace" && imageUrl) {
        return <img src={imageUrl(target.path)} alt={alt ?? ""} title={title} loading="lazy" />;
      }
      const label = alt || "image";
      if (target.kind === "external") {
        return (
          <a
            className="md-image-remote"
            href={target.href}
            target="_blank"
            rel="noopener noreferrer"
            title="Remote images are not loaded in the preview. Click to open."
          >
            [image: {label}]
          </a>
        );
      }
      return <span className="md-image-remote">[image: {label}]</span>;
    },
  };

  return (
    <div
      ref={containerRef}
      className="markdown-preview"
      role="document"
      aria-label="Markdown preview"
      tabIndex={0}
    >
      <article className="markdown-body">
        <Markdown remarkPlugins={REMARK_PLUGINS} components={components} skipHtml>
          {source}
        </Markdown>
      </article>
    </div>
  );
}
