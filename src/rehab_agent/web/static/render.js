/**
 * DOM builders for chat messages, tool cards, command cards, welcome state, and copy buttons.
 */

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

export const STARTER_PROMPTS = [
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

const ALLOWED_TOOL_STATUSES = new Set(["running", "ok", "error", "cancelled", "interrupted"]);

function sanitizeToolStatus(rawStatus, fallback = "running") {
  const status = String(rawStatus || "").toLowerCase();
  return ALLOWED_TOOL_STATUSES.has(status) ? status : fallback;
}

export function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = Object.hasOwn(ICONS, name) ? ICONS[name] : "";
  return svg;
}

export function formatNumber(n) {
  return typeof n === "number" ? n.toLocaleString() : "0";
}

export function previewJson(value, maxChars = 110) {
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

export function createCopyButton(getRawMarkdown, ariaLabel) {
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "copy-btn";
  copyBtn.setAttribute("aria-label", ariaLabel);

  let resetTimer = null;
  const setCopyLabel = (copied) => {
    const label = document.createElement("span");
    label.textContent = copied ? "Copied" : "Copy";
    copyBtn.replaceChildren(icon(copied ? "check" : "copy"), label);
    copyBtn.classList.toggle("copied", copied);
  };
  setCopyLabel(false);

  copyBtn.addEventListener("click", async () => {
    const raw = getRawMarkdown();
    if (!raw || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(raw);
      if (resetTimer !== null) {
        clearTimeout(resetTimer);
      }
      setCopyLabel(true);
      resetTimer = setTimeout(() => {
        setCopyLabel(false);
        resetTimer = null;
      }, 1400);
    } catch {
      // Ignore clipboard permission denials.
    }
  });

  return copyBtn;
}

export function createToolCardElement(tc) {
  const details = document.createElement("details");
  details.className = "tool-card";
  if (tc.tool_use_id) {
    details.dataset.toolUseId = tc.tool_use_id;
  }

  const summary = document.createElement("summary");

  const safeStatus = sanitizeToolStatus(tc.status, "running");
  const dot = document.createElement("span");
  dot.className = `tool-dot ${safeStatus}`;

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
  outputPre.textContent =
    tc.error || tc.result_preview || (tc.status === "running" ? "Running..." : "(no preview)");
  outputBlock.append(outputLabel, outputPre);
  body.appendChild(outputBlock);

  details.appendChild(body);
  return details;
}

export function updateToolCardElement(details, tc) {
  const status = sanitizeToolStatus(tc.status, "ok");
  const dot = details.querySelector(".tool-dot");
  if (dot) {
    dot.className = `tool-dot ${status}`;
  }
  const dur = details.querySelector(".tool-duration");
  if (dur) {
    dur.textContent =
      tc.duration_ms != null ? `${Math.round(tc.duration_ms)}ms` : status;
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

export function createUserMessageElement(text) {
  const row = document.createElement("div");
  row.className = "message-row user";
  const bubble = document.createElement("div");
  bubble.className = "user-bubble";
  bubble.textContent = text;
  row.appendChild(bubble);
  return row;
}

export function createAssistantMessageElement(msg) {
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

  const copyBtn = createCopyButton(() => card.dataset.rawMarkdown || "", "Copy response");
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

export function createCommandResultElement(data) {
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
  const copyBtn = createCopyButton(() => card.dataset.rawMarkdown || "", "Copy command output");
  header.append(titleWrap, copyBtn);
  card.appendChild(header);

  const prose = document.createElement("div");
  prose.className = "markdown-body";
  prose.innerHTML = renderMarkdown(data.markdown || "");
  card.appendChild(prose);

  row.appendChild(card);
  return row;
}

export function createWelcomeCardElement(onSelectStarter) {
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
    btn.addEventListener("click", () => onSelectStarter(prompt));
    grid.appendChild(btn);
  }

  card.append(mark, h2, p, disclaimer, grid);
  return card;
}

export function renderSessionListElement(container, state, onSelectSession) {
  container.innerHTML = "";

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
    container.appendChild(empty);
    return;
  }

  for (const s of items) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `session-item${s.session_id === state.sessionId ? " active" : ""}`;
    btn.addEventListener("click", () => onSelectSession(s.session_id));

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

    container.appendChild(btn);
  }
}
