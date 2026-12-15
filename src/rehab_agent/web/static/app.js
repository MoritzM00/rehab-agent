import { runChatTurn } from "/static/chat.js";
import {
  createAssistantMessageElement,
  createCommandResultElement,
  createUserMessageElement,
  createWelcomeCardElement,
  formatNumber,
  icon,
  renderSessionListElement,
} from "/static/render.js";
import {
  handleSlashKeydown,
  hideSlashMenu,
  updateSlashMenu,
} from "/static/slash.js";
import { extractHttpError } from "/static/sse.js";

const state = {
  sessionId: null,
  sessions: [],
  messages: [],
  usage: null,
  streaming: false,
  commandRunning: false,
  abortController: null,
  sessionLoadSeq: 0,
  sessionLoadAbort: null,
  apiKeyConfigured: true,
  commands: [],
  kbSlugs: [],
  exerciseSlugs: [],
  slashMatches: [],
  slashSelectedIndex: 0,
};

const els = {
  sessionMenu: document.getElementById("session-menu"),
  sessionMenuBtn: document.getElementById("session-menu-btn"),
  sessionPopover: document.getElementById("session-popover"),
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
  composerWrap: document.getElementById("composer-wrap"),
  slashMenu: document.getElementById("slash-menu"),
  composerForm: document.getElementById("composer-form"),
  messageInput: document.getElementById("message-input"),
  sendBtn: document.getElementById("send-btn"),
  stopBtn: document.getElementById("stop-btn"),
};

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
  els.themeToggleBtn.replaceChildren(icon(theme === "dark" ? "sun" : "moon"));
  els.themeToggleBtn.title = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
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

function toggleSessionPopover(open) {
  const next = typeof open === "boolean" ? open : els.sessionPopover.hidden;
  els.sessionPopover.hidden = !next;
  els.sessionMenuBtn.setAttribute("aria-expanded", String(next));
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
  els.messagesContainer.setAttribute("aria-busy", String(streaming));
}

function autoResizeTextarea() {
  const el = els.messageInput;
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
}

function renderSessionList() {
  renderSessionListElement(els.sessionList, state, (sessionId) => {
    if (state.streaming || sessionId === state.sessionId) {
      toggleSessionPopover(false);
      return;
    }
    selectSession(sessionId);
    toggleSessionPopover(false);
  });
}

function renderMessages() {
  els.messagesInner.innerHTML = "";
  if (state.messages.length === 0) {
    const welcome = createWelcomeCardElement((prompt) => {
      if (state.streaming) return;
      els.messageInput.value = prompt;
      autoResizeTextarea();
      els.messageInput.focus();
    });
    els.messagesInner.appendChild(welcome);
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

async function fetchCommands() {
  const res = await fetch("/api/commands");
  if (!res.ok) return;
  const data = await res.json();
  state.commands = Array.isArray(data.commands) ? data.commands : [];
  state.kbSlugs = Array.isArray(data.kb_slugs) ? data.kb_slugs : [];
  state.exerciseSlugs = Array.isArray(data?.exercise_slugs) ? data.exercise_slugs : [];
}

async function applySlashItem(item, { submitIfReady = false } = {}) {
  hideSlashMenu(els, state);
  if (submitIfReady && item.autoSubmit) {
    els.messageInput.value = "";
    autoResizeTextarea();
    await runSlashCommand(item.insertText);
    return;
  }
  els.messageInput.value = item.insertText;
  autoResizeTextarea();
  els.messageInput.focus();
  updateSlashMenu(els, state, applySlashItem);
}

async function runSlashCommand(rawCommand) {
  if (!rawCommand || state.streaming || state.commandRunning || !state.sessionId) return;

  const targetSessionId = state.sessionId;
  const startLoadSeq = state.sessionLoadSeq;
  state.commandRunning = true;
  hideSlashMenu(els, state);
  const welcomeCard = els.messagesInner.querySelector(".welcome-card");
  if (welcomeCard) {
    welcomeCard.remove();
  }

  try {
    const res = await fetch(
      `/api/sessions/${encodeURIComponent(targetSessionId)}/command`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command: rawCommand }),
      }
    );

    if (!res.ok) {
      throw new Error(await extractHttpError(res, "Command failed"));
    }

    const data = await res.json();
    if (
      state.streaming ||
      state.sessionId !== targetSessionId ||
      state.sessionLoadSeq !== startLoadSeq
    ) {
      return;
    }

    if (
      (data.action === "switch_session" || data.action === "new_session") &&
      data.target_session_id
    ) {
      await selectSession(data.target_session_id);
      if (data.refresh_sessions) {
        await fetchSessions();
      }
      return;
    }

    els.messagesInner.appendChild(createUserMessageElement(rawCommand));
    els.messagesInner.appendChild(createCommandResultElement(data));
    scrollToBottom(true);

    const lower = rawCommand.toLowerCase();
    const tasks = [];
    if (data.refresh_sessions) tasks.push(fetchSessions());
    if (lower.startsWith("/kb") || lower.startsWith("/exercises")) tasks.push(fetchCommands());
    if (tasks.length > 0) {
      await Promise.all(tasks);
    }
  } catch (err) {
    if (
      state.streaming ||
      state.sessionId !== targetSessionId ||
      state.sessionLoadSeq !== startLoadSeq
    ) {
      return;
    }
    els.messagesInner.appendChild(createUserMessageElement(rawCommand));
    els.messagesInner.appendChild(
      createCommandResultElement({
        title: "Command Error",
        markdown: err && err.message ? err.message : "Failed to execute slash command.",
        status: "error",
      })
    );
    scrollToBottom(true);
  } finally {
    state.commandRunning = false;
    els.messageInput.focus();
  }
}

async function selectSession(sessionId) {
  const reqSeq = ++state.sessionLoadSeq;
  if (state.sessionLoadAbort) {
    state.sessionLoadAbort.abort();
  }
  const controller = new AbortController();
  state.sessionLoadAbort = controller;

  let res;
  let data;
  try {
    res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/messages`, {
      signal: controller.signal,
    });
    if (reqSeq !== state.sessionLoadSeq) return false;
    if (!res.ok) {
      showBanner(`Could not load session '${sessionId}'.`, { isError: true });
      return false;
    }
    data = await res.json();
  } catch (err) {
    if (err && err.name === "AbortError") return false;
    if (reqSeq === state.sessionLoadSeq) {
      showBanner(`Could not load session '${sessionId}'.`, { isError: true });
    }
    return false;
  }

  if (reqSeq !== state.sessionLoadSeq) return false;

  state.sessionId = sessionId;
  els.activeSessionLabel.textContent = sessionId;
  syncUrlSession(sessionId);
  state.messages = Array.isArray(data.messages) ? data.messages : [];
  updateUsagePill(data.usage);
  renderSessionList();
  renderMessages();
  return true;
}

async function createNewSession(optionalName = "") {
  try {
    const res = await fetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: optionalName || null }),
    });
    if (!res.ok) {
      showBanner("Failed to create a new session.", { isError: true });
      return false;
    }
    const data = await res.json();
    const ok = await selectSession(data.session_id);
    els.messageInput.focus();
    return ok;
  } catch {
    showBanner("Failed to create a new session.", { isError: true });
    return false;
  }
}

async function sendMessage(text) {
  await runChatTurn(text, {
    state,
    els,
    callbacks: {
      showBanner,
      scrollToBottom,
      setStreamingUI,
      updateUsagePill,
      refreshAfterTurn: () => Promise.all([fetchSessions(), fetchCommands()]),
    },
  });
}

function bindEvents() {
  els.themeToggleBtn.addEventListener("click", () => {
    const current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    setTheme(current === "dark" ? "light" : "dark");
  });

  els.sessionMenuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleSessionPopover();
  });

  document.addEventListener("click", (e) => {
    if (!els.sessionPopover.hidden && !els.sessionMenu.contains(e.target)) {
      toggleSessionPopover(false);
    }
    if (!els.slashMenu.hidden && !els.composerWrap.contains(e.target)) {
      hideSlashMenu(els, state);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !els.sessionPopover.hidden) {
      toggleSessionPopover(false);
      els.sessionMenuBtn.focus();
    }
  });

  els.refreshSessionsBtn.addEventListener("click", () => {
    els.refreshSessionsBtn.classList.remove("spinning");
    void els.refreshSessionsBtn.offsetWidth;
    els.refreshSessionsBtn.classList.add("spinning");
    fetchSessions().catch(() => {
      showBanner("Could not refresh sessions.", { isError: true });
    });
    if (state.sessionId && !state.streaming) {
      void selectSession(state.sessionId);
    }
  });

  els.newSessionForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.streaming) return;
    const customName = els.newSessionInput.value.trim();
    els.newSessionInput.value = "";
    await createNewSession(customName);
    toggleSessionPopover(false);
  });

  els.messageInput.addEventListener("input", () => {
    autoResizeTextarea();
    updateSlashMenu(els, state, applySlashItem);
  });

  els.messageInput.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (handleSlashKeydown(e, els, state, applySlashItem)) {
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  els.composerForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = els.messageInput.value.trim();
    if (!text || state.streaming || state.commandRunning) return;
    hideSlashMenu(els, state);
    els.messageInput.value = "";
    autoResizeTextarea();
    if (text.startsWith("/")) {
      await runSlashCommand(text);
      return;
    }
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
  try {
    await Promise.all([fetchHealth(), fetchSessions(), fetchCommands()]);

    const urlSession = new URLSearchParams(window.location.search).get("session");
    let loaded = false;
    if (urlSession) {
      loaded = await selectSession(urlSession);
    }
    if (!loaded) {
      if (state.sessions.length > 0) {
        await selectSession(state.sessions[0].session_id);
      } else {
        await createNewSession();
      }
    }
  } catch {
    showBanner("Failed to connect to local rehab-agent server.", { isError: true });
  } finally {
    els.messageInput.focus();
  }
}

bootstrap();
