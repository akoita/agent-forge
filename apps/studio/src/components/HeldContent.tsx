import type { HeldFilesContent } from "../types/acp";
import { visibleText } from "../utils/visibleText";

/** New files held outside the project: each path with its content. */
export function HeldContent({ files }: { files: HeldFilesContent }) {
  return (
    <>
      <dl className="approval-fields held-content">
        {files.paths.map((path) => {
          const text = files.content[path];
          return (
            <div key={path} className="is-long">
              <dt>{visibleText(path)}</dt>
              {typeof text === "string" ? <dd>{visibleText(text)}</dd> : null}
            </div>
          );
        })}
      </dl>
      {files.notShown.length > 0 ? (
        <div className="approval-private" role="note">
          Not shown: {visibleText(files.notShown.join(", "))}.
        </div>
      ) : null}
    </>
  );
}
