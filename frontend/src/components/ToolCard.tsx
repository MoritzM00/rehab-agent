import { memo, type ReactElement, useMemo } from "react";
import { sanitizeToolStatus, stringifyJsonPretty } from "../lib/format.ts";
import {
  formatDurationMs,
  formatToolArgSummary,
  formatToolLabel,
  getAgentLabel,
  isSubagentCall,
} from "../lib/toolPresentation.ts";
import type { ToolCallRecord } from "../types/api.ts";

interface ToolCardProps {
  toolCall: ToolCallRecord;
  nested?: boolean;
}

export const ToolCard = memo(function ToolCard({
  toolCall,
  nested = false,
}: ToolCardProps): ReactElement {
  const safeStatus = sanitizeToolStatus(toolCall.status, "running");
  const isSubagent = isSubagentCall(toolCall);
  const label = formatToolLabel(toolCall.tool_name);
  const argSummary = formatToolArgSummary(toolCall.tool_input);
  const prettyInput = useMemo(
    () => stringifyJsonPretty(toolCall.tool_input),
    [toolCall.tool_input],
  );
  const formattedDuration = formatDurationMs(toolCall.duration_ms);
  const durationLabel =
    toolCall.status === "running" ? "running…" : formattedDuration || safeStatus;
  const outputText =
    toolCall.error ||
    toolCall.result_preview ||
    (toolCall.status === "running" ? "Running..." : "(no preview)");

  return (
    <details
      className={`tool-card${nested ? " nested" : ""}`}
      data-tool-use-id={toolCall.tool_use_id || undefined}
      data-tool-name={toolCall.tool_name || undefined}
    >
      <summary>
        <span className={`tool-dot ${safeStatus}`} />
        {!nested && isSubagent ? (
          <span className="tool-agent-badge">{getAgentLabel(toolCall)}</span>
        ) : null}
        <span className="tool-label">{label}</span>
        {argSummary ? (
          <span className="tool-args-preview" title={argSummary}>
            {argSummary}
          </span>
        ) : (
          <span className="tool-args-spacer" />
        )}
        <span className="tool-duration">{durationLabel}</span>
      </summary>
      <div className="tool-body">
        <div className="tool-meta-row">
          <span className="tool-raw-name">{toolCall.tool_name || "tool"}</span>
          {isSubagent ? (
            <span className="tool-agent-badge subtle">{getAgentLabel(toolCall)}</span>
          ) : null}
        </div>
        <div>
          <div className="tool-body-label">Input</div>
          <pre>{prettyInput}</pre>
        </div>
        <div className="tool-output-block">
          <div className="tool-body-label">{toolCall.error ? "Error" : "Result preview"}</div>
          <pre>{outputText}</pre>
        </div>
      </div>
    </details>
  );
});
