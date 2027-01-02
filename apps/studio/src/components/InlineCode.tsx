import { Fragment } from "react";

/** One line of text in which `words between backticks` show as code. */
export function InlineCode({ text }: { text: string }) {
  return (
    <>
      {text.split(/`([^`]+)`/).map((part, idx) =>
        idx % 2 === 1 ? <code key={idx}>{part}</code> : <Fragment key={idx}>{part}</Fragment>,
      )}
    </>
  );
}
