import { type ReactElement, useEffect, useRef, useState } from "react";
import type { Theme } from "../hooks/useTheme.ts";
import { formatNumber } from "../lib/format.ts";
import type { SessionSummary, UsageSummary } from "../types/api.ts";
import { BookIcon, ChevronDownIcon, MoonIcon, SunIcon } from "./Icons.tsx";
import { SessionPopover } from "./SessionPopover.tsx";
import { UsagePopover } from "./UsagePopover.tsx";

interface TopbarProps {
  sessionId: string | null;
  sessions: readonly SessionSummary[];
  activeMessageCount: number;
  modelId: string;
  usage: UsageSummary | null;
  streaming: boolean;
  theme: Theme;
  knowledgeOpen: boolean;
  onToggleKnowledge: () => void;
  onToggleTheme: () => void;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: (optionalName: string) => Promise<void>;
  onRefreshSessions: () => void;
}

function formatUsagePill(usage: UsageSummary | null): string {
  const totals = usage?.totals;
  if (!totals || (!totals.total_tokens && totals.latest_context_size == null)) {
    return "";
  }
  const parts: string[] = [];
  if (totals.latest_context_size != null) {
    parts.push(`ctx ${formatNumber(totals.latest_context_size)}`);
  }
  if (totals.total_tokens > 0) {
    parts.push(`total ${formatNumber(totals.total_tokens)} tok`);
  }
  return parts.join(" · ");
}

export function Topbar({
  sessionId,
  sessions,
  activeMessageCount,
  modelId,
  usage,
  streaming,
  theme,
  knowledgeOpen,
  onToggleKnowledge,
  onToggleTheme,
  onSelectSession,
  onCreateSession,
  onRefreshSessions,
}: TopbarProps): ReactElement {
  const [popoverOpen, setPopoverOpen] = useState(false);
  const [usageOpen, setUsageOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const usageMenuRef = useRef<HTMLDivElement>(null);
  const usageTriggerRef = useRef<HTMLButtonElement>(null);

  const usageText = formatUsagePill(usage);

  useEffect(() => {
    if (!usageText) {
      setUsageOpen(false);
    }
  }, [usageText]);

  useEffect(() => {
    if (!popoverOpen) return;
    const handleDocumentClick = (e: MouseEvent) => {
      if (menuRef.current && e.target instanceof Node && !menuRef.current.contains(e.target)) {
        setPopoverOpen(false);
      }
    };
    const handleKeydown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPopoverOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("click", handleDocumentClick);
    document.addEventListener("keydown", handleKeydown);
    return () => {
      document.removeEventListener("click", handleDocumentClick);
      document.removeEventListener("keydown", handleKeydown);
    };
  }, [popoverOpen]);

  useEffect(() => {
    if (!usageOpen) return;
    const handleDocumentClick = (e: MouseEvent) => {
      if (
        usageMenuRef.current &&
        e.target instanceof Node &&
        !usageMenuRef.current.contains(e.target)
      ) {
        setUsageOpen(false);
      }
    };
    const handleKeydown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setUsageOpen(false);
        usageTriggerRef.current?.focus();
      }
    };
    document.addEventListener("click", handleDocumentClick);
    document.addEventListener("keydown", handleKeydown);
    return () => {
      document.removeEventListener("click", handleDocumentClick);
      document.removeEventListener("keydown", handleKeydown);
    };
  }, [usageOpen]);

  const baseUrl = import.meta.env.BASE_URL;

  return (
    <header className="topbar">
      <div className="topbar-left">
        <a href="/" className="brand-logo-link" aria-label="Rehab Agent">
          <img
            src={`${baseUrl}logo-light.png`}
            alt="rehab-agent"
            className="brand-logo logo-light"
          />
          <img src={`${baseUrl}logo-dark.png`} alt="rehab-agent" className="brand-logo logo-dark" />
        </a>

        <span className="topbar-divider" aria-hidden="true" />

        <div className="session-menu" id="session-menu" ref={menuRef}>
          <button
            ref={triggerRef}
            id="session-menu-btn"
            className="session-trigger"
            type="button"
            aria-haspopup="true"
            aria-expanded={popoverOpen}
            aria-controls="session-popover"
            title="Switch or create a session"
            onClick={(e) => {
              e.stopPropagation();
              setUsageOpen(false);
              setPopoverOpen((prev) => !prev);
            }}
          >
            <span id="active-session-label" className="session-pill">
              {sessionId ?? "Loading…"}
            </span>
            <ChevronDownIcon className="chevron" />
          </button>

          <SessionPopover
            open={popoverOpen}
            sessions={sessions}
            activeSessionId={sessionId}
            activeMessageCount={activeMessageCount}
            streaming={streaming}
            onSelectSession={onSelectSession}
            onCreateSession={onCreateSession}
            onRefresh={onRefreshSessions}
            onClose={() => setPopoverOpen(false)}
          />
        </div>
      </div>

      <div className="topbar-right">
        <span id="model-badge" className="meta-badge" title="Configured Gemini model">
          {modelId}
        </span>
        <div className="usage-menu" id="usage-menu" ref={usageMenuRef} hidden={!usageText}>
          <button
            ref={usageTriggerRef}
            id="usage-pill"
            className="usage-pill usage-trigger"
            type="button"
            hidden={!usageText}
            aria-haspopup="dialog"
            aria-expanded={usageOpen}
            aria-controls="usage-popover"
            title="Inspect token usage and context size"
            onClick={(e) => {
              e.stopPropagation();
              setPopoverOpen(false);
              setUsageOpen((prev) => !prev);
            }}
          >
            <span className="usage-pill-text">{usageText}</span>
            <ChevronDownIcon className="chevron" />
          </button>

          <UsagePopover
            open={usageOpen && Boolean(usageText)}
            usage={usage}
            onClose={() => setUsageOpen(false)}
          />
        </div>
        <button
          id="knowledge-toggle-btn"
          className={`topbar-kb-btn${knowledgeOpen ? " active" : ""}`}
          type="button"
          aria-expanded={knowledgeOpen}
          aria-controls="knowledge-panel"
          title="Toggle local knowledge base (⌘K / Ctrl+K)"
          onClick={onToggleKnowledge}
        >
          <BookIcon />
          <span>Knowledge</span>
        </button>
        <button
          id="theme-toggle-btn"
          className="icon-btn"
          type="button"
          aria-label="Toggle color theme"
          title={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
          onClick={onToggleTheme}
        >
          {theme === "dark" ? <SunIcon /> : <MoonIcon />}
        </button>
      </div>
    </header>
  );
}
