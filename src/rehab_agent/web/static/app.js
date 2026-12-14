import { renderMarkdown } from "/static/markdown.js";

const ICONS = {
  pulse: '<path d="M3 12h4l2.5-6 5 12 2.5-6h4" />',
  clipboard:
    '<rect x="8" y="3" width="8" height="4" rx="1" /><path d="M16 5h2a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2" /><path d="M9 12h6M9 16h4" />',
  checkin: '<circle cx="12" cy="12" r="9" /><path d="M8 12.5l2.5 2.5L16 9.5" />',
  plan: '<path d="M4 19V9M10 19V5M16 19v-7M22 19H2" />',
  shield: '<path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3z" />',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V6a2 2 0 0 1 2-2h9" />',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5" />',
  sun: '<circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" />',
  terminal: '<polyline points="4 17 10 11 4 5" /><line x1="12" y1="19" x2="20" y2="19" />',
};

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = ICONS[name] || "";
  return svg;
}

const STARTER_PROMPTS = [
  {
    icon: "clipboard",
    title: "Review my context",
    prompt: "Review my saved rehab context, precautions, and current plan.",
  },
  {
    icon: "checkin",
    title: "Log a check-in",
    prompt: "I want to log a workout check-in with my pain levels today.",
  },
  {
    icon: "plan",
    title: "Build a plan",
    prompt: "Help me build an evidence-based 2-pillar rehab plan for my doctor-diagnosed condition.",
  },
];

const state = {
  sessionId: null,
  sessions: [],
  messages: [],
  usage: null,
  streaming: false,
  abortController: null,
  apiKeyConfigured: true,
  commands: [],
  kbSlugs: [],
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
        toggleSessionPopover(false);
        return;
      }
      selectSession(s.session_id);
      toggleSessionPopover(false);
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
      ? "running…"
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

  const avatar = document.createElement("span");
  avatar.className = "assistant-avatar";
  avatar.appendChild(icon("pulse"));
  row.appendChild(avatar);

  const card = document.createElement("article");
  card.className = "assistant-card";

  const header = document.createElement("div");
  header.className = "assistant-header";

  const roleSpan = document.createElement("span");
  roleSpan.className = "assistant-role";
  roleSpan.textContent = "Rehab Agent";

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "copy-btn";
  copyBtn.setAttribute("aria-label", "Copy response");
  const setCopyLabel = (copied) => {
    const label = document.createElement("span");
    label.textContent = copied ? "Copied" : "Copy";
    copyBtn.replaceChildren(icon(copied ? "check" : "copy"), label);
    copyBtn.classList.toggle("copied", copied);
  };
  setCopyLabel(false);
  copyBtn.addEventListener("click", async () => {
    const raw = card.dataset.rawMarkdown || "";
    if (!raw || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(raw);
      setCopyLabel(true);
      setTimeout(() => setCopyLabel(false), 1400);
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

function createCommandResultElement(data) {
  const row = document.createElement("div");
  row.className = "message-row assistant command-row";

  const avatar = document.createElement("span");
  avatar.className = "assistant-avatar command-avatar";
  avatar.appendChild(icon("terminal"));
  row.appendChild(avatar);

  const card = document.createElement("article");
  card.className = `assistant-card command-card${data.status === "error" ? " error" : ""}`;
  card.dataset.rawMarkdown = data.markdown || "";

  const header = document.createElement("div");
  header.className = "assistant-header";

  const titleWrap = document.createElement("div");
  titleWrap.className = "command-title-wrap";

  const roleSpan = document.createElement("span");
  roleSpan.className = "assistant-role";
  roleSpan.textContent = data.title || "Command";

  const badge = document.createElement("span");
  badge.className = "command-badge";
  badge.textContent = "Local · 0 tokens";

  titleWrap.append(roleSpan, badge);

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "copy-btn";
  copyBtn.setAttribute("aria-label", "Copy command output");
  const setCopyLabel = (copied) => {
    const label = document.createElement("span");
    label.textContent = copied ? "Copied" : "Copy";
    copyBtn.replaceChildren(icon(copied ? "check" : "copy"), label);
    copyBtn.classList.toggle("copied", copied);
  };
  setCopyLabel(false);
  copyBtn.addEventListener("click", async () => {
    const raw = card.dataset.rawMarkdown || "";
    if (!raw || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(raw);
      setCopyLabel(true);
      setTimeout(() => setCopyLabel(false), 1400);
    } catch {
      // Ignore clipboard permission denials.
    }
  });

  header.append(titleWrap, copyBtn);
  card.appendChild(header);

  const prose = document.createElement("div");
  prose.className = "markdown-body";
  prose.innerHTML = renderMarkdown(data.markdown || "");
  card.appendChild(prose);

  row.appendChild(card);
  return row;
}

function renderWelcomeState() {
  const card = document.createElement("div");
  card.className = "welcome-card";

  const mark = document.createElement("div");
  mark.className = "welcome-mark";
  mark.appendChild(icon("pulse"));

  const h2 = document.createElement("h2");
  h2.textContent = "How’s your recovery going?";

  const p = document.createElement("p");
  p.textContent =
    "Track doctor-diagnosed conditions, review evidence-backed rehab plans, and log check-ins. Everything stays on this machine and syncs live with the CLI.";

  const disclaimer = document.createElement("div");
  disclaimer.className = "disclaimer-pill";
  const disclaimerText = document.createElement("span");
  disclaimerText.textContent =
    "Non-diagnostic educational support · Always follow your clinician's precautions";
  disclaimer.append(icon("shield"), disclaimerText);

  const grid = document.createElement("div");
  grid.className = "starter-grid";

  for (const starter of STARTER_PROMPTS) {
    const { prompt } = starter;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "starter-btn";
    const iconWrap = document.createElement("span");
    iconWrap.className = "starter-icon";
    iconWrap.appendChild(icon(starter.icon));
    const title = document.createElement("span");
    title.className = "starter-title";
    title.textContent = starter.title;
    const desc = document.createElement("span");
    desc.textContent = prompt;
    btn.append(iconWrap, title, desc);
    btn.addEventListener("click", () => {
      if (state.streaming) return;
      els.messageInput.value = prompt;
      autoResizeTextarea();
      els.messageInput.focus();
    });
    grid.appendChild(btn);
  }

  card.append(mark, h2, p, disclaimer, grid);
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

async function fetchCommands() {
  const res = await fetch("/api/commands");
  if (!res.ok) return;
  const data = await res.json();
  state.commands = Array.isArray(data.commands) ? data.commands : [];
  state.kbSlugs = Array.isArray(data.kb_slugs) ? data.kb_slugs : [];
}

function hideSlashMenu() {
  state.slashMatches = [];
  state.slashSelectedIndex = 0;
  els.slashMenu.hidden = true;
  els.slashMenu.innerHTML = "";
}

function computeSlashMatches(rawValue) {
  if (!rawValue.startsWith("/") || rawValue.includes("\n")) return [];

  const spaceIdx = rawValue.indexOf(" ");
  if (spaceIdx === -1) {
    const query = rawValue.toLowerCase();
    return state.commands
      .filter((c) => c.name.startsWith(query))
      .map((c) => ({
        label: c.name,
        argHint: c.arg_hint || "",
        description: c.description || "",
        insertText: c.arg_hint ? `${c.name} ` : c.name,
        autoSubmit: !c.arg_hint,
      }));
  }

  const cmd = rawValue.slice(0, spaceIdx).toLowerCase();
  const argRaw = rawValue.slice(spaceIdx + 1);
  const argQuery = argRaw.trim().toLowerCase();

  if (cmd === "/kb") {
    return state.kbSlugs
      .filter((slug) => slug.toLowerCase().includes(argQuery))
      .slice(0, 8)
      .map((slug) => ({
        label: `/kb ${slug}`,
        argHint: "",
        description: "Open Topic Knowledge Base",
        insertText: `/kb ${slug}`,
        autoSubmit: true,
      }));
  }

  if (cmd === "/resume") {
    return state.sessions
      .filter((s) => s.session_id.toLowerCase().includes(argQuery))
      .slice(0, 8)
      .map((s) => ({
        label: `/resume ${s.session_id}`,
        argHint: "",
        description: s.preview || `${s.message_count || 0} messages`,
        insertText: `/resume ${s.session_id}`,
        autoSubmit: true,
      }));
  }

  if (cmd === "/channels" && !argRaw.trimStart().includes(" ")) {
    const subs = [
      { sub: "list", hint: "", desc: "List trusted YouTube channels", auto: true },
      { sub: "add", hint: "<name> [@handle]", desc: "Add or update a trusted channel", auto: false },
      { sub: "remove", hint: "<name|@handle>", desc: "Remove a trusted channel", auto: false },
    ];
    return subs
      .filter((item) => item.sub.startsWith(argQuery))
      .map((item) => ({
        label: `/channels ${item.sub}`,
        argHint: item.hint,
        description: item.desc,
        insertText: item.auto ? `/channels ${item.sub}` : `/channels ${item.sub} `,
        autoSubmit: item.auto,
      }));
  }

  return [];
}

function renderSlashMenu() {
  if (state.slashMatches.length === 0) {
    hideSlashMenu();
    return;
  }

  els.slashMenu.innerHTML = "";
  state.slashMatches.forEach((item, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `slash-item${idx === state.slashSelectedIndex ? " active" : ""}`;
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-selected", String(idx === state.slashSelectedIndex));

    const left = document.createElement("span");
    left.className = "slash-item-left";

    const cmdSpan = document.createElement("span");
    cmdSpan.className = "slash-cmd";
    cmdSpan.textContent = item.label;
    left.appendChild(cmdSpan);

    if (item.argHint) {
      const argSpan = document.createElement("span");
      argSpan.className = "slash-args";
      argSpan.textContent = item.argHint;
      left.appendChild(argSpan);
    }

    const descSpan = document.createElement("span");
    descSpan.className = "slash-desc";
    descSpan.textContent = item.description;

    btn.append(left, descSpan);
    btn.addEventListener("mousedown", (e) => {
      // Prevent textarea blur before selection executes.
      e.preventDefault();
    });
    btn.addEventListener("click", async () => {
      await applySlashItem(item, { submitIfReady: true });
    });
    els.slashMenu.appendChild(btn);
  });

  els.slashMenu.hidden = false;
}

function updateSlashMenu() {
  if (state.streaming) {
    hideSlashMenu();
    return;
  }
  const matches = computeSlashMatches(els.messageInput.value);
  state.slashMatches = matches;
  state.slashSelectedIndex = 0;
  renderSlashMenu();
}

async function applySlashItem(item, { submitIfReady = false } = {}) {
  hideSlashMenu();
  if (submitIfReady && item.autoSubmit) {
    els.messageInput.value = "";
    autoResizeTextarea();
    await runSlashCommand(item.insertText);
    return;
  }
  els.messageInput.value = item.insertText;
  autoResizeTextarea();
  els.messageInput.focus();
  updateSlashMenu();
}

async function runSlashCommand(rawCommand) {
  if (!rawCommand || state.streaming || !state.sessionId) return;

  hideSlashMenu();
  const welcomeCard = els.messagesInner.querySelector(".welcome-card");
  if (welcomeCard) {
    welcomeCard.remove();
  }

  try {
    const res = await fetch(
      `/api/sessions/${encodeURIComponent(state.sessionId)}/command`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command: rawCommand }),
      }
    );

    if (!res.ok) {
      let detail = `Command failed (${res.status})`;
      try {
        const errJson = await res.json();
        if (errJson && errJson.detail) detail = errJson.detail;
      } catch {
        // Ignore JSON parse failures.
      }
      throw new Error(detail);
    }

    const data = await res.json();

    if (
      (data.action === "switch_session" || data.action === "new_session") &&
      data.target_session_id
    ) {
      await selectSession(data.target_session_id);
      if (data.refresh_sessions) {
        await fetchSessions();
      }
      els.messageInput.focus();
      return;
    }

    els.messagesInner.appendChild(createUserMessageElement(rawCommand));
    els.messagesInner.appendChild(createCommandResultElement(data));
    scrollToBottom(true);

    if (data.refresh_sessions) {
      await fetchSessions();
    }
    if (rawCommand.toLowerCase().startsWith("/kb")) {
      await fetchCommands();
    }
  } catch (err) {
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
    els.messageInput.focus();
  }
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

  // Clear welcome screen on first message without wiping any local slash-command cards.
  const welcomeCard = els.messagesInner.querySelector(".welcome-card");
  if (welcomeCard) {
    welcomeCard.remove();
  }

  state.messages.push({ role: "user", text, tool_calls: [] });
  els.messagesInner.appendChild(createUserMessageElement(text));

  const assistantMsg = { role: "assistant", text: "", tool_calls: [] };
  state.messages.push(assistantMsg);
  const { row, card, toolList, prose } = createAssistantMessageElement(assistantMsg);

  const thinkingEl = document.createElement("div");
  thinkingEl.className = "thinking-row";
  thinkingEl.innerHTML =
    '<span class="thinking-dots"><span></span><span></span><span></span></span><span class="thinking-label">Thinking…</span>';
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
    await Promise.all([fetchSessions(), fetchCommands()]);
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

  els.sessionMenuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleSessionPopover();
  });

  document.addEventListener("click", (e) => {
    if (!els.sessionPopover.hidden && !els.sessionMenu.contains(e.target)) {
      toggleSessionPopover(false);
    }
    if (!els.slashMenu.hidden && !els.composerWrap.contains(e.target)) {
      hideSlashMenu();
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
    toggleSessionPopover(false);
  });

  els.messageInput.addEventListener("input", () => {
    autoResizeTextarea();
    updateSlashMenu();
  });

  els.messageInput.addEventListener("keydown", async (e) => {
    if (!els.slashMenu.hidden && state.slashMatches.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.slashSelectedIndex = (state.slashSelectedIndex + 1) % state.slashMatches.length;
        renderSlashMenu();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        state.slashSelectedIndex =
          (state.slashSelectedIndex - 1 + state.slashMatches.length) % state.slashMatches.length;
        renderSlashMenu();
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        hideSlashMenu();
        return;
      }
      if (e.key === "Tab") {
        e.preventDefault();
        await applySlashItem(state.slashMatches[state.slashSelectedIndex], {
          submitIfReady: false,
        });
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) {
        const selected = state.slashMatches[state.slashSelectedIndex];
        const current = els.messageInput.value.trim();
        const isExactCommand =
          current.toLowerCase() === selected.label.toLowerCase() ||
          current.toLowerCase() === selected.insertText.trim().toLowerCase();
        if (!isExactCommand) {
          e.preventDefault();
          await applySlashItem(selected, { submitIfReady: true });
          return;
        }
      }
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  els.composerForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = els.messageInput.value.trim();
    if (!text || state.streaming) return;
    hideSlashMenu();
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
  await Promise.all([fetchHealth(), fetchSessions(), fetchCommands()]);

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
