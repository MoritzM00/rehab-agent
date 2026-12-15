/**
 * Slash-command autocomplete menu with keyboard navigation and ARIA support.
 */

export function computeSlashMatches(rawValue, state) {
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
    return (state.kbSlugs || [])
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

  if (cmd === "/exercises") {
    return (state.exerciseSlugs || [])
      .filter((slug) => slug.toLowerCase().includes(argQuery))
      .slice(0, 8)
      .map((slug) => ({
        label: `/exercises ${slug}`,
        argHint: "",
        description: "Open Exercise Card",
        insertText: `/exercises ${slug}`,
        autoSubmit: true,
      }));
  }

  if (cmd === "/resume") {
    return (state.sessions || [])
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

export function hideSlashMenu(els, state) {
  state.slashMatches = [];
  state.slashSelectedIndex = 0;
  els.slashMenu.hidden = true;
  els.slashMenu.innerHTML = "";
  els.messageInput.setAttribute("aria-expanded", "false");
  els.messageInput.removeAttribute("aria-activedescendant");
}

export function renderSlashMenu(els, state, onSelectItem) {
  if (state.slashMatches.length === 0) {
    hideSlashMenu(els, state);
    return;
  }

  els.slashMenu.innerHTML = "";
  let activeBtn = null;
  state.slashMatches.forEach((item, idx) => {
    const isActive = idx === state.slashSelectedIndex;
    const optionId = `slash-option-${idx}`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.id = optionId;
    btn.className = `slash-item${isActive ? " active" : ""}`;
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-selected", String(isActive));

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
      await onSelectItem(item, { submitIfReady: true });
    });
    els.slashMenu.appendChild(btn);
    if (isActive) {
      activeBtn = btn;
    }
  });

  els.slashMenu.hidden = false;
  els.messageInput.setAttribute("aria-expanded", "true");
  if (activeBtn) {
    els.messageInput.setAttribute("aria-activedescendant", activeBtn.id);
    if (typeof activeBtn.scrollIntoView === "function") {
      activeBtn.scrollIntoView({ block: "nearest" });
    }
  }
}

export function updateSlashMenu(els, state, onSelectItem) {
  if (state.streaming) {
    hideSlashMenu(els, state);
    return;
  }
  state.slashMatches = computeSlashMatches(els.messageInput.value, state);
  state.slashSelectedIndex = 0;
  renderSlashMenu(els, state, onSelectItem);
}

export function handleSlashKeydown(e, els, state, onSelectItem) {
  if (e.isComposing || els.slashMenu.hidden || state.slashMatches.length === 0) {
    return false;
  }

  if (e.key === "ArrowDown") {
    e.preventDefault();
    state.slashSelectedIndex = (state.slashSelectedIndex + 1) % state.slashMatches.length;
    renderSlashMenu(els, state, onSelectItem);
    return true;
  }
  if (e.key === "ArrowUp") {
    e.preventDefault();
    state.slashSelectedIndex =
      (state.slashSelectedIndex - 1 + state.slashMatches.length) % state.slashMatches.length;
    renderSlashMenu(els, state, onSelectItem);
    return true;
  }
  if (e.key === "Escape") {
    e.preventDefault();
    hideSlashMenu(els, state);
    return true;
  }
  if (e.key === "Tab") {
    e.preventDefault();
    void onSelectItem(state.slashMatches[state.slashSelectedIndex], { submitIfReady: false });
    return true;
  }
  if (e.key === "Enter" && !e.shiftKey) {
    const selected = state.slashMatches[state.slashSelectedIndex];
    const current = els.messageInput.value.trim();
    const isExactCommand =
      current.toLowerCase() === selected.label.toLowerCase() ||
      current.toLowerCase() === selected.insertText.trim().toLowerCase();
    if (!isExactCommand) {
      e.preventDefault();
      void onSelectItem(selected, { submitIfReady: true });
      return true;
    }
  }

  return false;
}
