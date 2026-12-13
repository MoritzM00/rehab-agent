import { renderMarkdown } from "/static/markdown.js";

const STARTER_PROMPTS = [
  "Review my saved rehab context, precautions, and current plan.",
  "I want to log a workout check-in with my pain levels today.",
  "Help me build an evidence-based 2-pillar rehab plan for my doctor-diagnosed condition.",
];

const state = {
  sessionId: null,
  sessions: [],
  messages: [],
  usage: null,
  streaming: false,
  abortController: null,
  apiKeyConfigured: true,
};

const els = {
  sidebar: document.getElementById("sidebar"),
  sidebarBackdrop: document.getElementById("sidebar-backdrop"),
  openSidebarBtn: document.getElementById("open-sidebar-btn"),
  closeSidebarBtn: document.getElementById("close-sidebar-btn"),
  newSessionForm: document.getElementById("new-session-form"),
  newSessionInput: document.getElementById("new-session-input"),
  refreshSessionsBtn: document.getElementById("refresh-sessions-btn"),
  sessionList: document.getElementById("session-list"),
  activeSessionLabel: document.getElementById("active-session-label"),
  modelBadge: document.getElementById("model-badge"),
  usagePill: document.getElementById("usage-pill"),
  themeToggleBtn: document.getElementById("theme-toggle-btn"),
  statusBanner: document.getElementById("status-banner"),
  messagesContainer: document.getElementById("messages-container"),
  messagesInner: document.getElementById("messages-inner"),
  composerForm: document.getElementById("composer-form"),
  messageInput: document.getElementById("message-input"),
  sendBtn: document.getElementById("send-btn"),
  stopBtn: document.getElementById("stop-btn"),
};

function formatNumber(n) {
  return typeof n === "number" ? n.toLocaleString() : "0";
}

function previewJson(value, maxChars = 110) {
  let text = "";
  try {
    text = typeof value === "string" ? value : JSON.stringify(value);
  } catch {
    text = String(value ?? "");
  }
  const compact = text.replace(/\s+/g, " ").trim();
  if (compact === "{}") return "";
  return compact.length <= maxChars ? compact : `${compact.slice(0, maxChars).trimEnd()}...`;
}

function showBanner(message, { isError = false } = {}) {
  if (!message) {
    els.statusBanner.hidden = true;
    els.statusBanner.textContent = "";
    els.statusBanner.classList.remove("error");
    return;
  }
  els.statusBanner.textContent = message;
  els.statusBanner.classList.toggle("error", isError);
  els.statusBanner.hidden = false;
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem("rehab-agent-theme", theme);
  } catch {
    // Ignore storage quota / privacy mode errors.
  }
  els.themeToggleBtn.textContent = theme === "dark" ? "Light mode" : "Dark mode";
}

function initTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem("rehab-agent-theme");
  } catch {
    saved = null;
  }
  const prefersDark =
    window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  setTheme(saved || (prefersDark ? "dark" : "light"));
}

function toggleSidebar(open) {
  els.sidebar.classList.toggle("open", open);
  els.sidebarBackdrop.hidden = !open;
}

function syncUrlSession(sessionId) {
  if (!sessionId) return;
  const url = new URL(window.location.href);
  url.searchParams.set("session", sessionId);
  window.history.replaceState({}, "", url);
}

function updateUsagePill(usage) {
  state.usage = usage;
  const totals = usage && usage.totals;
  if (!totals || (!totals.total_tokens && totals.latest_context_size == null)) {
    els.usagePill.hidden = true;
    return;
  }
  const parts = [];
  if (totals.latest_context_size != null) {
    parts.push(`ctx ${formatNumber(totals.latest_context_size)}`);
  }
  if (totals.total_tokens > 0) {
    parts.push(`total ${formatNumber(totals.total_tokens)} tok`);
  }
  els.usagePill.textContent = parts.join(" · ");
  els.usagePill.hidden = parts.length === 0;
}

function isNearBottom() {
  const el = els.messagesContainer;
  return el.scrollHeight - el.scrollTop - el.clientHeight < 96;
}

function scrollToBottom(force = false) {
  if (force || isNearBottom()) {
    els.messagesContainer.scrollTop = els.messagesContainer.scrollHeight;
  }
}

function setStreamingUI(streaming) {
  state.streaming = streaming;
  els.sendBtn.hidden = streaming;
  els.stopBtn.hidden = !streaming;
  els.messageInput.disabled = streaming;
}

function renderSessionList() {
  els.sessionList.innerHTML = "";

  const knownIds = new Set(state.sessions.map((s) => s.session_id));
  const items = [...state.sessions];
  if (state.sessionId && !knownIds.has(state.sessionId)) {
    items.unshift({
      session_id: state.sessionId,
      message_count: state.messages.length,
      total_tokens: 0,
      preview: "New unsaved session",
    });
  }

  if (items.length === 0) {
    const empty = document.createElement("div");
    empty.className = "session-empty";
    empty.textContent = "No saved sessions yet.";
    els.sessionList.appendChild(empty);
    return;
  }

  for (const s of items) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `session-item${s.session_id === state.sessionId ? " active" : ""}`;
    btn.addEventListener("click", () => {
      if (state.streaming || s.session_id === state.sessionId) {
        toggleSidebar(false);
        return;
      }
      selectSession(s.session_id);
      toggleSidebar(false);
    });

    const titleRow = document.createElement("div");
    titleRow.className = "session-item-title";

    const idSpan = document.createElement("span");
    idSpan.className = "session-item-id";
    idSpan.textContent = s.session_id;
    idSpan.title = s.session_id;

    const badge = document.createElement("span");
    badge.className = "session-item-badge";
    badge.textContent = s.message_count ? `${s.message_count} msg` : "new";

    titleRow.append(idSpan, badge);
    btn.appendChild(titleRow);

    if (s.preview) {
      const preview = document.createElement("div");
      preview.className = "session-item-preview";
      preview.textContent = s.preview;
      btn.appendChild(preview);
    }

    els.sessionList.appendChild(btn);
  }
}

function createToolCardElement(tc) {
  const details = document.createElement("details");
  details.className = "tool-card";
  if (tc.tool_use_id) {
    details.dataset.toolUseId = tc.tool_use_id;
  }

  const summary = document.createElement("summary");

  const dot = document.createElement("span");
  dot.className = `tool-dot ${tc.status || "running"}`;

  const name = document.createElement("span");
  name.className = "tool-name";
  name.textContent = tc.tool_name || "tool";

  const args = document.createElement("span");
  args.className = "tool-args-preview";
  args.textContent = previewJson(tc.tool_input);

  const dur = document.createElement("span");
  dur.className = "tool-duration";
  dur.textContent =
    tc.status === "running"
      ? "running..."
      : tc.duration_ms != null
        ? `${Math.round(tc.duration_ms)}ms`
        : tc.status || "";

  summary.append(dot, name, args, dur);
  details.appendChild(summary);

  const body = document.createElement("div");
  body.className = "tool-body";

  const inputBlock = document.createElement("div");
  const inputLabel = document.createElement("div");
  inputLabel.className = "tool-body-label";
  inputLabel.textContent = "Input";
  const inputPre = document.createElement("pre");
  try {
    inputPre.textContent = JSON.stringify(tc.tool_input ?? {}, null, 2);
  } catch {
    inputPre.textContent = String(tc.tool_input ?? "");
  }
  inputBlock.append(inputLabel, inputPre);
  body.appendChild(inputBlock);

  const outputBlock = document.createElement("div");
  outputBlock.className = "tool-output-block";
  const outputLabel = document.createElement("div");
  outputLabel.className = "tool-body-label";
  outputLabel.textContent = tc.error ? "Error" : "Result preview";
  const outputPre = document.createElement("pre");
  outputPre.textContent = tc.error || tc.result_preview || (tc.status === "running" ? "Running..." : "(no preview)");
  outputBlock.append(outputLabel, outputPre);
  body.appendChild(outputBlock);

  details.appendChild(body);
  return details;
}

function updateToolCardElement(details, tc) {
  const dot = details.querySelector(".tool-dot");
  if (dot) {
    dot.className = `tool-dot ${tc.status === "error" ? "error" : "ok"}`;
  }
  const dur = details.querySelector(".tool-duration");
  if (dur) {
    dur.textContent =
      tc.duration_ms != null
        ? `${Math.round(tc.duration_ms)}ms`
        : tc.status === "error"
          ? "error"
          : "ok";
  }
  const outputLabel = details.querySelector(".tool-output-block .tool-body-label");
  const outputPre = details.querySelector(".tool-output-block pre");
  if (outputLabel) {
    outputLabel.textContent = tc.error ? "Error" : "Result preview";
  }
  if (outputPre) {
    outputPre.textContent = tc.error || tc.result_preview || "(completed)";
  }
}

function createUserMessageElement(text) {
  const row = document.createElement("div");
  row.className = "message-row user";
  const bubble = document.createElement("div");
  bubble.className = "user-bubble";
  bubble.textContent = text;
  row.appendChild(bubble);
  return row;
}

function createAssistantMessageElement(msg) {
  const row = document.createElement("div");
  row.className = "message-row assistant";

  const card = document.createElement("article");
  card.className = "assistant-card";

  const header = document.createElement("div");
  header.className = "assistant-header";

  const roleSpan = document.createElement("span");
  roleSpan.className = "assistant-role";
  roleSpan.textContent = "Rehab Agent";

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "ghost-btn";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", async () => {
    const raw = card.dataset.rawMarkdown || "";
    if (!raw || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(raw);
      copyBtn.textContent = "Copied";
      setTimeout(() => {
        copyBtn.textContent = "Copy";
      }, 1400);
    } catch {
      // Ignore clipboard permission denials.
    }
  });

  header.append(roleSpan, copyBtn);
  card.appendChild(header);

  const toolList = document.createElement("div");
  toolList.className = "tool-list";
  toolList.hidden = true;
  if (Array.isArray(msg.tool_calls) && msg.tool_calls.length > 0) {
    toolList.hidden = false;
    for (const tc of msg.tool_calls) {
      toolList.appendChild(createToolCardElement(tc));
    }
  }
  card.appendChild(toolList);

  const prose = document.createElement("div");
  prose.className = "markdown-body";
  const rawText = msg.text || "";
  card.dataset.rawMarkdown = rawText;
  if (rawText) {
    prose.innerHTML = renderMarkdown(rawText);
  }
  card.appendChild(prose);

  row.appendChild(card);
  return { row, card, toolList, prose };
}

function renderWelcomeState() {
  const card = document.createElement("div");
  card.className = "welcome-card";

  const h2 = document.createElement("h2");
  h2.textContent = "Personal Rehab Companion";

  const p = document.createElement("p");
  p.textContent =
    "Track doctor-diagnosed conditions, review evidence-backed 2-pillar rehab plans, and log check-ins. Everything stays local and shares sessions live with the CLI.";

  const disclaimer = document.createElement("div");
  disclaimer.className = "disclaimer-pill";
  disclaimer.textContent =
    "Non-diagnostic educational support · Always follow your clinician's precautions";

  const grid = document.createElement("div");
  grid.className = "starter-grid";

  for (const prompt of STARTER_PROMPTS) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "starter-btn";
    btn.textContent = prompt;
    btn.addEventListener("click", () => {
      if (state.streaming) return;
      els.messageInput.value = prompt;
      autoResizeTextarea();
      els.messageInput.focus();
    });
    grid.appendChild(btn);
  }

  card.append(h2, p, disclaimer, grid);
  els.messagesInner.appendChild(card);
}

function renderMessages() {
  els.messagesInner.innerHTML = "";
  if (state.messages.length === 0) {
    renderWelcomeState();
    return;
  }
  for (const msg of state.messages) {
    if (msg.role === "user") {
      els.messagesInner.appendChild(createUserMessageElement(msg.text));
    } else {
      const { row } = createAssistantMessageElement(msg);
      els.messagesInner.appendChild(row);
    }
  }
  scrollToBottom(true);
}

async function fetchHealth() {
  const res = await fetch("/api/health");
  if (!res.ok) return;
  const data = await res.json();
  els.modelBadge.textContent = data.model_id || "";
  state.apiKeyConfigured = Boolean(data.api_key_configured);
  if (!state.apiKeyConfigured) {
    showBanner(
      "GEMINI_API_KEY is missing in .env. Add your key and restart `rehab-agent web` to chat."
    );
  }
}

async function fetchSessions() {
  const res = await fetch("/api/sessions");
  if (!res.ok) return;
  const data = await res.json();
  state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
  renderSessionList();
}

async function selectSession(sessionId) {
  state.sessionId = sessionId;
  els.activeSessionLabel.textContent = sessionId;
  syncUrlSession(sessionId);
  renderSessionList();

  const res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/messages`);
  if (!res.ok) {
    showBanner(`Could not load session '${sessionId}'.`, { isError: true });
    return;
  }
  const data = await res.json();
  state.messages = Array.isArray(data.messages) ? data.messages : [];
  updateUsagePill(data.usage);
  renderMessages();
}

async function createNewSession(optionalName = "") {
  const res = await fetch("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: optionalName || null }),
  });
  if (!res.ok) {
    showBanner("Failed to create a new session.", { isError: true });
    return;
  }
  const data = await res.json();
  await selectSession(data.session_id);
  els.messageInput.focus();
}

function parseSseBlock(rawBlock) {
  let eventName = "message";
  const dataLines = [];
  for (const line of rawBlock.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) return null;
  try {
    return { event: eventName, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return { event: eventName, data: { raw: dataLines.join("\n") } };
  }
}

async function sendMessage(text) {
  if (!text || state.streaming || !state.sessionId) return;

  showBanner(
    state.apiKeyConfigured
      ? ""
      : "GEMINI_API_KEY is missing in .env. Add your key and restart `rehab-agent web` to chat."
  );

  // Clear welcome screen on first message.
  if (state.messages.length === 0) {
    els.messagesInner.innerHTML = "";
  }

  state.messages.push({ role: "user", text, tool_calls: [] });
  els.messagesInner.appendChild(createUserMessageElement(text));

  const assistantMsg = { role: "assistant", text: "", tool_calls: [] };
  state.messages.push(assistantMsg);
  const { row, card, toolList, prose } = createAssistantMessageElement(assistantMsg);

  const thinkingEl = document.createElement("div");
  thinkingEl.className = "thinking-row";
  thinkingEl.innerHTML = '<span class="tool-dot running"></span><span>Thinking...</span>';
  card.insertBefore(thinkingEl, prose);

  els.messagesInner.appendChild(row);
  scrollToBottom(true);

  const abortController = new AbortController();
  state.abortController = abortController;
  setStreamingUI(true);

  let needsParagraphBreak = false;
  const toolCardsById = new Map();

  try {
    const response = await fetch(`/api/sessions/${encodeURIComponent(state.sessionId)}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
      signal: abortController.signal,
    });

    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try {
        const errJson = await response.json();
        if (errJson && errJson.detail) detail = errJson.detail;
      } catch {
        // Ignore JSON parse failures on non-JSON errors.
      }
      throw new Error(detail);
    }

    if (!response.body) {
      throw new Error("Streaming response body is unavailable in this browser.");
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

      let sepIdx = buffer.indexOf("\n\n");
      while (sepIdx !== -1) {
        const block = buffer.slice(0, sepIdx);
        buffer = buffer.slice(sepIdx + 2);
        sepIdx = buffer.indexOf("\n\n");

        const parsed = parseSseBlock(block);
        if (!parsed) continue;
        const { event, data } = parsed;

        if (event === "text_delta" && typeof data.text === "string") {
          thinkingEl.hidden = true;
          if (needsParagraphBreak && assistantMsg.text && !assistantMsg.text.endsWith("\n\n")) {
            assistantMsg.text += assistantMsg.text.endsWith("\n") ? "\n" : "\n\n";
          }
          needsParagraphBreak = false;
          assistantMsg.text += data.text;
          card.dataset.rawMarkdown = assistantMsg.text;
          prose.innerHTML = renderMarkdown(assistantMsg.text);
          scrollToBottom(false);
        } else if (event === "tool_start") {
          thinkingEl.hidden = false;
          const tc = {
            tool_use_id: data.tool_use_id || `tool-${assistantMsg.tool_calls.length + 1}`,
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
          toolCardsById.set(tc.tool_use_id, { tc, el: toolEl });
          if (assistantMsg.text) {
            needsParagraphBreak = true;
          }
          scrollToBottom(false);
        } else if (event === "tool_end") {
          const id = data.tool_use_id;
          const entry = id ? toolCardsById.get(id) : null;
          if (entry) {
            entry.tc.status = data.status === "error" || data.error ? "error" : "ok";
            entry.tc.duration_ms = data.duration_ms ?? null;
            entry.tc.error = data.error ?? null;
            entry.tc.result_preview = data.result_preview || "";
            updateToolCardElement(entry.el, entry.tc);
          }
          scrollToBottom(false);
        } else if (event === "done") {
          thinkingEl.remove();
          if (data.usage) {
            updateUsagePill(data.usage);
            const turns = data.usage.turns || [];
            if (turns.length > 0) {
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
          scrollToBottom(false);
        } else if (event === "error") {
          thinkingEl.remove();
          const errDiv = document.createElement("div");
          errDiv.className = "error-inline";
          errDiv.textContent = data.message || "An error occurred while running the agent.";
          card.appendChild(errDiv);
          scrollToBottom(true);
        }
      }
    }
  } catch (err) {
    thinkingEl.remove();
    const isAbort = err && err.name === "AbortError";
    const notice = document.createElement("div");
    notice.className = isAbort ? "turn-footer" : "error-inline";
    notice.textContent = isAbort
      ? "Generation stopped."
      : err && err.message
        ? err.message
        : "Unexpected error during streaming.";
    card.appendChild(notice);
    scrollToBottom(true);
  } finally {
    if (thinkingEl.isConnected) {
      thinkingEl.remove();
    }
    state.abortController = null;
    setStreamingUI(false);
    await fetchSessions();
    els.messageInput.focus();
  }
}

function autoResizeTextarea() {
  const el = els.messageInput;
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
}

function bindEvents() {
  els.themeToggleBtn.addEventListener("click", () => {
    const current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    setTheme(current === "dark" ? "light" : "dark");
  });

  els.openSidebarBtn.addEventListener("click", () => toggleSidebar(true));
  els.closeSidebarBtn.addEventListener("click", () => toggleSidebar(false));
  els.sidebarBackdrop.addEventListener("click", () => toggleSidebar(false));

  els.refreshSessionsBtn.addEventListener("click", () => {
    fetchSessions();
    if (state.sessionId && !state.streaming) {
      selectSession(state.sessionId);
    }
  });

  els.newSessionForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.streaming) return;
    const customName = els.newSessionInput.value.trim();
    els.newSessionInput.value = "";
    await createNewSession(customName);
    toggleSidebar(false);
  });

  els.messageInput.addEventListener("input", autoResizeTextarea);

  els.messageInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  els.composerForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = els.messageInput.value.trim();
    if (!text || state.streaming) return;
    els.messageInput.value = "";
    autoResizeTextarea();
    await sendMessage(text);
  });

  els.stopBtn.addEventListener("click", () => {
    if (state.abortController) {
      state.abortController.abort();
    }
  });
}

async function bootstrap() {
  initTheme();
  bindEvents();
  await Promise.all([fetchHealth(), fetchSessions()]);

  const urlSession = new URLSearchParams(window.location.search).get("session");
  if (urlSession) {
    await selectSession(urlSession);
  } else if (state.sessions.length > 0) {
    await selectSession(state.sessions[0].session_id);
  } else {
    await createNewSession();
  }
}

bootstrap();
