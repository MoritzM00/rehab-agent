import { memo, type ReactElement, useMemo } from "react";
import {
  extractToolOutcomes,
  formatSubagentGroupSummary,
  getAgentLabel,
  groupToolCalls,
  type ToolOutcomeTarget,
} from "../lib/toolPresentation.ts";
import type { ToolCallRecord } from "../types/api.ts";
import { CheckIcon } from "./Icons.tsx";
import { ToolCard } from "./ToolCard.tsx";

export interface ToolTimelineProps {
  toolCalls: readonly ToolCallRecord[];
  onOpenKnowledge?: (target: ToolOutcomeTarget) => void;
}

function getCallKey(tc: ToolCallRecord, index: number): string {
  return tc.tool_use_id ? `${tc.tool_use_id}-${index}` : `${tc.tool_name}-${index}`;
}

export const ToolTimeline = memo(function ToolTimeline({
  toolCalls,
  onOpenKnowledge,
}: ToolTimelineProps): ReactElement | null {
  const groups = useMemo(() => groupToolCalls(toolCalls), [toolCalls]);
  const outcomes = useMemo(() => extractToolOutcomes(toolCalls), [toolCalls]);

  if (toolCalls.length === 0) return null;

  return (
    <div className="tool-timeline">
      <div className="tool-list">
        {groups.map((group, groupIdx) => {
          const key = getCallKey(group.call, groupIdx);
          if (group.children.length === 0) {
            return <ToolCard key={key} toolCall={group.call} />;
          }

          const firstChild = group.children[0];
          const subagentLabel = firstChild ? getAgentLabel(firstChild) : "Researcher";
          const subagentSummary = formatSubagentGroupSummary(group.children);

          return (
            <div key={key} className="tool-group">
              <ToolCard toolCall={group.call} />
              <div
                className="tool-subagent-group"
                data-parent-tool-use-id={group.call.tool_use_id || undefined}
              >
                <div className="tool-subagent-header">
                  <span className="tool-agent-badge">{subagentLabel}</span>
                  <span className="tool-subagent-summary">{subagentSummary}</span>
                </div>
                <div className="tool-subagent-list">
                  {group.children.map((child, childIdx) => (
                    <ToolCard key={getCallKey(child, childIdx)} toolCall={child} nested />
                  ))}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {outcomes.length > 0 ? (
        <section className="tool-outcomes" aria-label="Saved updates">
          {outcomes.map((outcome) => {
            const target = outcome.target;
            if (target && onOpenKnowledge) {
              return (
                <button
                  key={outcome.key}
                  type="button"
                  className="outcome-pill interactive"
                  title={
                    target.kind === "rehab" ? "Open in My Rehab panel" : "Open in Knowledge panel"
                  }
                  onClick={() => onOpenKnowledge(target)}
                >
                  <CheckIcon />
                  <span>{outcome.label}</span>
                  <span className="outcome-arrow" aria-hidden="true">
                    ↗
                  </span>
                </button>
              );
            }
            return (
              <span key={outcome.key} className="outcome-pill">
                <CheckIcon />
                <span>{outcome.label}</span>
              </span>
            );
          })}
        </section>
      ) : null}
    </div>
  );
});
