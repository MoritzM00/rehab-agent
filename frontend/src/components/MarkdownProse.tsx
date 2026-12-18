import { type ReactElement, useMemo } from "react";
import { renderMarkdown } from "../lib/markdown/index.ts";

interface MarkdownProseProps {
  source: string;
  className?: string;
}

/** Render sanitized Markdown (raw HTML disabled, safe link schemes only). */
export function MarkdownProse({ source, className }: MarkdownProseProps): ReactElement {
  const html = useMemo(() => (source ? renderMarkdown(source) : ""), [source]);
  const classes = className ? `markdown-body ${className}` : "markdown-body";
  // biome-ignore lint/security/noDangerouslySetInnerHtml: markdown-it renders with html:false and strict URL validation
  return <div className={classes} dangerouslySetInnerHTML={{ __html: html }} />;
}
