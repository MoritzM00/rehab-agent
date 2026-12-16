import type { ReactElement } from "react";
import { previewJson, sanitizeToolStatus, stringifyJsonPretty } from "../lib/format.ts";
import type { ToolCallRecord } from "../types/api.ts";

interface ToolCardProps {
  toolCall: ToolCallRecord;
}

export function ToolCard({ toolCall }: ToolCardProps): ReactElement {
  const safeStatus = sanitizeToolStatus(toolCall.status, "running");
  const durationLabel =
    toolCall.status === "running"
      ? "running…"
      : toolCall.duration_ms != null
        ? `${Math.round(toolCall.duration_ms)}ms`
        : safeStatus;
  const outputText =
    toolCall.error ||
    toolCall.result_preview ||
    (toolCall.status === "running" ? "Running..." : "(no preview)");

  return (
    <details className="tool-card" data-tool-use-id={toolCall.tool_use_id || undefined}>
      <summary>
        <span className={`tool-dot ${safeStatus}`} />
        <span className="tool-name">{toolCall.tool_name || "tool"}</span>
        <span className="tool-args-preview">{previewJson(toolCall.tool_input)}</span>
        <span className="tool-duration">{durationLabel}</span>
      </summary>
      <div className="tool-body">
        <div>
          <div className="tool-body-label">Input</div>
          <pre>{stringifyJsonPretty(toolCall.tool_input)}</pre>
        </div>
        <div className="tool-output-block">
          <div className="tool-body-label">{toolCall.error ? "Error" : "Result preview"}</div>
          <pre>{outputText}</pre>
        </div>
      </div>
    </details>
  );
}
