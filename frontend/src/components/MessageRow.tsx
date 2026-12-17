import { type ReactElement, useEffect, useRef, useState } from "react";
import { formatNumber } from "../lib/format.ts";
import { getLiveStatusText, type ToolOutcomeTarget } from "../lib/toolPresentation.ts";
import type { TimelineItem } from "../types/api.ts";
import { BrandMark, CheckIcon, CopyIcon, TerminalIcon } from "./Icons.tsx";
import { MarkdownProse } from "./MarkdownProse.tsx";
import { ToolTimeline } from "./ToolTimeline.tsx";

interface CopyButtonProps {
  rawMarkdown: string;
  ariaLabel: string;
}

function CopyButton({ rawMarkdown, ariaLabel }: CopyButtonProps): ReactElement {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    if (!rawMarkdown || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(rawMarkdown);
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
      }
      setCopied(true);
      timerRef.current = setTimeout(() => {
        setCopied(false);
        timerRef.current = null;
      }, 1400);
    } catch {
      // Ignore clipboard permission denials.
    }
  };

  return (
    <button
      type="button"
      className={`copy-btn${copied ? " copied" : ""}`}
      aria-label={ariaLabel}
      onClick={handleCopy}
    >
      {copied ? <CheckIcon /> : <CopyIcon />}
      <span>{copied ? "Copied" : "Copy"}</span>
    </button>
  );
}

interface MessageRowProps {
  item: TimelineItem;
  onOpenKnowledge?: (target: ToolOutcomeTarget) => void;
}

export function MessageRow({ item, onOpenKnowledge }: MessageRowProps): ReactElement {
  if (item.kind === "user") {
    return (
      <div className="message-row user">
        <div className="user-bubble">{item.text}</div>
      </div>
    );
  }

  if (item.kind === "command") {
    return (
      <div className="message-row assistant command-row">
        <span className="assistant-avatar command-avatar">
          <TerminalIcon />
        </span>
        <article
          className={`assistant-card command-card${item.status === "error" ? " error" : ""}`}
          data-raw-markdown={item.markdown}
        >
          <div className="assistant-header">
            <div className="command-title-wrap">
              <span className="assistant-role">{item.title || "Command"}</span>
              <span className="command-badge">Local · 0 tokens</span>
            </div>
            <CopyButton rawMarkdown={item.markdown} ariaLabel="Copy command output" />
          </div>
          <MarkdownProse source={item.markdown} />
        </article>
      </div>
    );
  }

  const footer = item.footer;
  const footerText = footer
    ? `tokens: ${formatNumber(footer.input_tokens)} in · ${formatNumber(footer.output_tokens)} out${
        footer.context_size != null ? ` · ctx ${formatNumber(footer.context_size)}` : ""
      }`
    : null;

  return (
    <div className="message-row assistant">
      <span className="assistant-avatar">
        <BrandMark />
      </span>
      <article className="assistant-card" data-raw-markdown={item.text}>
        <div className="assistant-header">
          <span className="assistant-role">Rehab Agent</span>
          <CopyButton rawMarkdown={item.text} ariaLabel="Copy response" />
        </div>

        {item.tool_calls.length > 0 ? (
          <ToolTimeline toolCalls={item.tool_calls} onOpenKnowledge={onOpenKnowledge} />
        ) : null}

        {item.thinking ? (
          <div className="thinking-row">
            <span className="thinking-dots">
              <span />
              <span />
              <span />
            </span>
            <span className="thinking-label">{getLiveStatusText(item.tool_calls)}</span>
          </div>
        ) : null}

        <MarkdownProse source={item.text} />

        {footerText ? <div className="turn-footer">{footerText}</div> : null}

        {item.notice ? (
          <div className={item.notice.isError ? "error-inline" : "turn-footer"}>
            {item.notice.text}
          </div>
        ) : null}
      </article>
    </div>
  );
}
