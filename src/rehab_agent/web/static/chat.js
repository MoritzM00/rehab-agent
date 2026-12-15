/**
 * Streaming chat turn controller (optimistic rendering, rAF throttling, tool cards, Stop/EOF cleanup).
 */

import { renderMarkdown } from "/static/markdown.js";
import {
  createAssistantMessageElement,
  createToolCardElement,
  createUserMessageElement,
  formatNumber,
  updateToolCardElement,
} from "/static/render.js";
import { extractHttpError, streamSseResponse } from "/static/sse.js";

function finalizeRunningToolCards(toolCardsById, status, reason) {
  for (const entry of toolCardsById.values()) {
    if (entry.tc.status === "running") {
      entry.tc.status = status;
      entry.tc.result_preview = reason;
      updateToolCardElement(entry.el, entry.tc);
    }
  }
}

export async function runChatTurn(text, { state, els, callbacks }) {
  if (!text || state.streaming || !state.sessionId) return;

  callbacks.showBanner(
    state.apiKeyConfigured
      ? ""
      : "GEMINI_API_KEY is missing in .env. Add your key and restart `rehab-agent web` to chat."
  );

  const welcomeCard = els.messagesInner.querySelector(".welcome-card");
  if (welcomeCard) {
    welcomeCard.remove();
  }

  const userMsg = { role: "user", text, tool_calls: [] };
  const assistantMsg = { role: "assistant", text: "", tool_calls: [] };
  state.messages.push(userMsg, assistantMsg);
  els.messagesInner.appendChild(createUserMessageElement(text));

  const { row, card, toolList, prose } = createAssistantMessageElement(assistantMsg);
  const thinkingEl = document.createElement("div");
  thinkingEl.className = "thinking-row";
  thinkingEl.innerHTML =
    '<span class="thinking-dots"><span></span><span></span><span></span></span><span class="thinking-label">Thinking…</span>';
  card.insertBefore(thinkingEl, prose);

  els.messagesInner.appendChild(row);
  callbacks.scrollToBottom(true);

  const abortController = new AbortController();
  state.abortController = abortController;
  callbacks.setStreamingUI(true);

  let needsParagraphBreak = false;
  let sawTerminalEvent = false;
  let streamStarted = false;
  let rafId = null;
  let markdownDirty = false;
  const previousTurnCount =
    state.usage && Array.isArray(state.usage.turns) ? state.usage.turns.length : 0;
  const toolCardsById = new Map();
  const pendingUnnamedIds = [];

  const flushMarkdown = () => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (markdownDirty) {
      markdownDirty = false;
      prose.innerHTML = renderMarkdown(assistantMsg.text);
      callbacks.scrollToBottom(false);
    }
  };

  const scheduleMarkdownRender = () => {
    markdownDirty = true;
    if (rafId !== null) return;
    rafId = requestAnimationFrame(() => {
      rafId = null;
      if (markdownDirty) {
        markdownDirty = false;
        prose.innerHTML = renderMarkdown(assistantMsg.text);
        callbacks.scrollToBottom(false);
      }
    });
  };

  const rollbackOptimisticMessages = () => {
    const idx = state.messages.indexOf(userMsg);
    if (idx !== -1) {
      state.messages.splice(idx, 2);
    }
  };

  try {
    const response = await fetch(`/api/sessions/${encodeURIComponent(state.sessionId)}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
      signal: abortController.signal,
    });

    if (!response.ok) {
      rollbackOptimisticMessages();
      throw new Error(await extractHttpError(response, "Request failed"));
    }

    streamStarted = true;
    await streamSseResponse(response, (event, data) => {
      if (event === "text_delta" && typeof data.text === "string") {
        thinkingEl.hidden = true;
        if (needsParagraphBreak && assistantMsg.text && !assistantMsg.text.endsWith("\n\n")) {
          assistantMsg.text += assistantMsg.text.endsWith("\n") ? "\n" : "\n\n";
        }
        needsParagraphBreak = false;
        assistantMsg.text += data.text;
        card.dataset.rawMarkdown = assistantMsg.text;
        scheduleMarkdownRender();
      } else if (event === "tool_start") {
        thinkingEl.hidden = false;
        const rawId = typeof data.tool_use_id === "string" ? data.tool_use_id.trim() : "";
        const resolvedId = rawId || `tool-${assistantMsg.tool_calls.length + 1}`;
        const tc = {
          tool_use_id: resolvedId,
          tool_name: data.tool_name || "tool",
          tool_input: data.tool_input || {},
          status: "running",
          duration_ms: null,
          error: null,
          result_preview: "",
        };
        assistantMsg.tool_calls.push(tc);
        toolList.hidden = false;
        const toolEl = createToolCardElement(tc);
        toolList.appendChild(toolEl);
        toolCardsById.set(resolvedId, { tc, el: toolEl });
        if (!rawId) {
          pendingUnnamedIds.push(resolvedId);
        }
        if (assistantMsg.text) {
          needsParagraphBreak = true;
        }
        callbacks.scrollToBottom(false);
      } else if (event === "tool_end") {
        const rawId = typeof data.tool_use_id === "string" ? data.tool_use_id.trim() : "";
        let entry = rawId ? toolCardsById.get(rawId) : null;
        if (!entry && !rawId && pendingUnnamedIds.length > 0) {
          const fallbackId = pendingUnnamedIds.shift();
          entry = toolCardsById.get(fallbackId) || null;
        }
        if (entry) {
          entry.tc.status = data.status === "error" || data.error ? "error" : "ok";
          entry.tc.duration_ms = data.duration_ms ?? null;
          entry.tc.error = data.error ?? null;
          entry.tc.result_preview = data.result_preview || "";
          updateToolCardElement(entry.el, entry.tc);
        }
        callbacks.scrollToBottom(false);
      } else if (event === "done") {
        sawTerminalEvent = true;
        flushMarkdown();
        thinkingEl.remove();
        finalizeRunningToolCards(
          toolCardsById,
          data.cancelled ? "cancelled" : "interrupted",
          data.cancelled ? "Stopped by user." : "Tool did not emit a completion event."
        );
        if (data.usage) {
          callbacks.updateUsagePill(data.usage);
          const turns = Array.isArray(data.usage.turns) ? data.usage.turns : [];
          if (turns.length > previousTurnCount) {
            const last = turns[turns.length - 1];
            const footer = document.createElement("div");
            footer.className = "turn-footer";
            const ctxPart =
              last.context_size != null ? ` · ctx ${formatNumber(last.context_size)}` : "";
            footer.textContent = `tokens: ${formatNumber(last.input_tokens)} in · ${formatNumber(
              last.output_tokens
            )} out${ctxPart}`;
            card.appendChild(footer);
          }
        }
        callbacks.scrollToBottom(false);
      } else if (event === "error") {
        sawTerminalEvent = true;
        flushMarkdown();
        thinkingEl.remove();
        finalizeRunningToolCards(toolCardsById, "interrupted", "Interrupted by error.");
        const errDiv = document.createElement("div");
        errDiv.className = "error-inline";
        errDiv.textContent = data.message || "An error occurred while running the agent.";
        card.appendChild(errDiv);
        callbacks.scrollToBottom(true);
      }
    });

    if (!sawTerminalEvent) {
      flushMarkdown();
      thinkingEl.remove();
      finalizeRunningToolCards(
        toolCardsById,
        "interrupted",
        "Connection closed before tool completed."
      );
      const notice = document.createElement("div");
      notice.className = "error-inline";
      notice.textContent = "Stream ended unexpectedly before completion.";
      card.appendChild(notice);
      callbacks.scrollToBottom(true);
    }
  } catch (err) {
    flushMarkdown();
    thinkingEl.remove();
    if (!streamStarted) {
      rollbackOptimisticMessages();
    }
    const isAbort = err && err.name === "AbortError";
    finalizeRunningToolCards(
      toolCardsById,
      isAbort ? "cancelled" : "interrupted",
      isAbort ? "Stopped by user." : "Interrupted before completion."
    );
    const notice = document.createElement("div");
    notice.className = isAbort ? "turn-footer" : "error-inline";
    notice.textContent = isAbort
      ? "Generation stopped."
      : err && err.message
        ? err.message
        : "Unexpected error during streaming.";
    card.appendChild(notice);
    callbacks.scrollToBottom(true);
  } finally {
    flushMarkdown();
    if (thinkingEl.isConnected) {
      thinkingEl.remove();
    }
    state.abortController = null;
    callbacks.setStreamingUI(false);
    try {
      await callbacks.refreshAfterTurn();
    } catch {
      // Non-fatal sidebar refresh error; still return focus to composer.
    }
    els.messageInput.focus();
  }
}
