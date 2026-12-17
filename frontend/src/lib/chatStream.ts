import type { TimelineItem, ToolCallRecord, ToolStatus, UsageSummary } from "../types/api.ts";
import { startChatStreamApi } from "./api.ts";
import { extractHttpError, streamSseResponse } from "./sse.ts";

export type AssistantTimelineItem = Extract<TimelineItem, { kind: "assistant" }>;

export interface StreamChatTurnParams {
  sessionId: string;
  message: string;
  signal: AbortSignal;
  previousTurnCount: number;
  updateAssistant: (updater: (item: AssistantTimelineItem) => AssistantTimelineItem) => void;
  onUsage: (usage: UsageSummary) => void;
  onScroll: (force: boolean) => void;
}

function finalizeRunningTools(
  toolCalls: readonly ToolCallRecord[],
  status: ToolStatus,
  reason: string,
): ToolCallRecord[] {
  return toolCalls.map((tc) =>
    tc.status === "running" ? { ...tc, status, result_preview: reason } : tc,
  );
}

export async function streamChatTurn({
  sessionId,
  message,
  signal,
  previousTurnCount,
  updateAssistant,
  onUsage,
  onScroll,
}: StreamChatTurnParams): Promise<void> {
  let accumulatedText = "";
  let needsParagraphBreak = false;
  let sawTerminalEvent = false;
  let rafId: number | null = null;
  let markdownDirty = false;
  const pendingUnnamedIds: string[] = [];
  let toolCount = 0;

  const flushMarkdown = () => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (markdownDirty) {
      markdownDirty = false;
      const snapshot = accumulatedText;
      updateAssistant((item) => ({ ...item, text: snapshot, thinking: false }));
      onScroll(false);
    }
  };

  const scheduleMarkdownRender = () => {
    markdownDirty = true;
    if (rafId !== null) return;
    rafId = requestAnimationFrame(() => {
      rafId = null;
      if (markdownDirty) {
        markdownDirty = false;
        const snapshot = accumulatedText;
        updateAssistant((item) => ({ ...item, text: snapshot, thinking: false }));
        onScroll(false);
      }
    });
  };

  try {
    const response = await startChatStreamApi(sessionId, message, signal);
    if (!response.ok) {
      throw new Error(await extractHttpError(response, "Request failed"));
    }

    await streamSseResponse(response, (event, data) => {
      if (event === "text_delta" && typeof data.text === "string") {
        if (needsParagraphBreak && accumulatedText && !accumulatedText.endsWith("\n\n")) {
          accumulatedText += accumulatedText.endsWith("\n") ? "\n" : "\n\n";
        }
        needsParagraphBreak = false;
        accumulatedText += data.text;
        scheduleMarkdownRender();
      } else if (event === "tool_start") {
        const rawId = typeof data.tool_use_id === "string" ? data.tool_use_id.trim() : "";
        toolCount += 1;
        const resolvedId = rawId || `tool-${toolCount}`;
        if (!rawId) {
          pendingUnnamedIds.push(resolvedId);
        }
        const toolInput =
          data.tool_input && typeof data.tool_input === "object" && !Array.isArray(data.tool_input)
            ? (data.tool_input as Record<string, unknown>)
            : {};
        const rawAgent = typeof data.agent === "string" && data.agent ? data.agent : undefined;
        const rawIsSubagent = typeof data.is_subagent === "boolean" ? data.is_subagent : undefined;
        const rawParentId =
          typeof data.parent_tool_use_id === "string"
            ? data.parent_tool_use_id || null
            : data.parent_tool_use_id === null
              ? null
              : undefined;
        const tc: ToolCallRecord = {
          tool_use_id: resolvedId,
          tool_name: typeof data.tool_name === "string" && data.tool_name ? data.tool_name : "tool",
          tool_input: toolInput,
          status: "running",
          duration_ms: null,
          error: null,
          result_preview: "",
          ...(rawAgent !== undefined ? { agent: rawAgent } : {}),
          ...(rawIsSubagent !== undefined ? { is_subagent: rawIsSubagent } : {}),
          ...(rawParentId !== undefined ? { parent_tool_use_id: rawParentId } : {}),
        };
        if (accumulatedText) {
          needsParagraphBreak = true;
        }
        updateAssistant((item) => ({
          ...item,
          thinking: true,
          tool_calls: [...item.tool_calls, tc],
        }));
        onScroll(false);
      } else if (event === "tool_end") {
        const rawId = typeof data.tool_use_id === "string" ? data.tool_use_id.trim() : "";
        const matchId = rawId || pendingUnnamedIds.shift() || "";
        if (matchId) {
          const nextStatus: ToolStatus = data.status === "error" || data.error ? "error" : "ok";
          const nextDuration = typeof data.duration_ms === "number" ? data.duration_ms : null;
          const nextError = data.error != null ? String(data.error) : null;
          const nextPreview = typeof data.result_preview === "string" ? data.result_preview : "";
          const nextAgent = typeof data.agent === "string" && data.agent ? data.agent : undefined;
          const nextIsSubagent =
            typeof data.is_subagent === "boolean" ? data.is_subagent : undefined;
          const nextParentId =
            typeof data.parent_tool_use_id === "string"
              ? data.parent_tool_use_id || null
              : data.parent_tool_use_id === null
                ? null
                : undefined;
          updateAssistant((item) => ({
            ...item,
            tool_calls: item.tool_calls.map((tc) =>
              tc.tool_use_id === matchId
                ? {
                    ...tc,
                    status: nextStatus,
                    duration_ms: nextDuration,
                    error: nextError,
                    result_preview: nextPreview,
                    ...(nextAgent !== undefined ? { agent: nextAgent } : {}),
                    ...(nextIsSubagent !== undefined ? { is_subagent: nextIsSubagent } : {}),
                    ...(nextParentId !== undefined ? { parent_tool_use_id: nextParentId } : {}),
                  }
                : tc,
            ),
          }));
        }
        onScroll(false);
      } else if (event === "done") {
        sawTerminalEvent = true;
        flushMarkdown();
        const isCancelled = Boolean(data.cancelled);
        const nextUsage =
          data.usage && typeof data.usage === "object" ? (data.usage as UsageSummary) : null;
        let footer: AssistantTimelineItem["footer"];
        if (nextUsage) {
          onUsage(nextUsage);
          const turns = Array.isArray(nextUsage.turns) ? nextUsage.turns : [];
          if (turns.length > previousTurnCount) {
            const last = turns[turns.length - 1];
            if (last) {
              footer = {
                input_tokens: last.input_tokens,
                output_tokens: last.output_tokens,
                context_size: last.context_size ?? null,
              };
            }
          }
        }
        updateAssistant((item) => ({
          ...item,
          thinking: false,
          tool_calls: finalizeRunningTools(
            item.tool_calls,
            isCancelled ? "cancelled" : "interrupted",
            isCancelled ? "Stopped by user." : "Tool did not emit a completion event.",
          ),
          footer,
        }));
        onScroll(false);
      } else if (event === "error") {
        sawTerminalEvent = true;
        flushMarkdown();
        const errMessage =
          typeof data.message === "string" && data.message
            ? data.message
            : "An error occurred while running the agent.";
        updateAssistant((item) => ({
          ...item,
          thinking: false,
          tool_calls: finalizeRunningTools(item.tool_calls, "interrupted", "Interrupted by error."),
          notice: { text: errMessage, isError: true },
        }));
        onScroll(true);
      }
    });

    if (!sawTerminalEvent) {
      flushMarkdown();
      updateAssistant((item) => ({
        ...item,
        thinking: false,
        tool_calls: finalizeRunningTools(
          item.tool_calls,
          "interrupted",
          "Connection closed before tool completed.",
        ),
        notice: { text: "Stream ended unexpectedly before completion.", isError: true },
      }));
      onScroll(true);
    }
  } catch (err) {
    flushMarkdown();
    const isAbort =
      (err instanceof DOMException || err instanceof Error) && err.name === "AbortError";
    const errText = isAbort
      ? "Generation stopped."
      : err instanceof Error && err.message
        ? err.message
        : "Unexpected error during streaming.";
    updateAssistant((item) => ({
      ...item,
      thinking: false,
      tool_calls: finalizeRunningTools(
        item.tool_calls,
        isAbort ? "cancelled" : "interrupted",
        isAbort ? "Stopped by user." : "Interrupted before completion.",
      ),
      notice: { text: errText, isError: !isAbort },
    }));
    onScroll(true);
  } finally {
    flushMarkdown();
  }
}
