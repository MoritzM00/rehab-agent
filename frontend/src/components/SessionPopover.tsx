import { type FormEvent, type ReactElement, useState } from "react";
import type { SessionSummary } from "../types/api.ts";
import { LockIcon, PlusIcon, RefreshIcon } from "./Icons.tsx";

interface SessionPopoverProps {
  open: boolean;
  sessions: readonly SessionSummary[];
  activeSessionId: string | null;
  activeMessageCount: number;
  streaming: boolean;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: (optionalName: string) => Promise<void>;
  onRefresh: () => void;
  onClose: () => void;
}

export function SessionPopover({
  open,
  sessions,
  activeSessionId,
  activeMessageCount,
  streaming,
  onSelectSession,
  onCreateSession,
  onRefresh,
  onClose,
}: SessionPopoverProps): ReactElement {
  const [newName, setNewName] = useState("");
  const [spinning, setSpinning] = useState(false);

  const knownIds = new Set(sessions.map((s) => s.session_id));
  const items: SessionSummary[] = [...sessions];
  if (activeSessionId && !knownIds.has(activeSessionId)) {
    items.unshift({
      session_id: activeSessionId,
      message_count: activeMessageCount,
      total_tokens: 0,
      preview: "New unsaved session",
    });
  }

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (streaming) return;
    const customName = newName.trim();
    setNewName("");
    await onCreateSession(customName);
    onClose();
  };

  const handleRefresh = () => {
    setSpinning(false);
    requestAnimationFrame(() => setSpinning(true));
    onRefresh();
  };

  return (
    <div
      id="session-popover"
      className="session-popover"
      role="dialog"
      aria-label="Conversation sessions"
      hidden={!open}
    >
      <div className="popover-actions">
        <form id="new-session-form" className="new-session-form" onSubmit={handleSubmit}>
          <input
            id="new-session-input"
            type="text"
            placeholder="Name a new session…"
            maxLength={120}
            aria-label="Optional name for new session"
            autoComplete="off"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
          />
          <button
            id="new-session-btn"
            className="primary-btn new-btn"
            type="submit"
            aria-label="Create new session"
            disabled={streaming}
          >
            <PlusIcon />
            <span>New</span>
          </button>
        </form>
      </div>

      <div className="popover-section-header">
        <span>Sessions</span>
        <button
          id="refresh-sessions-btn"
          className={`icon-btn small${spinning ? " spinning" : ""}`}
          type="button"
          title="Refresh sessions from disk (syncs CLI sessions)"
          aria-label="Refresh sessions"
          onClick={handleRefresh}
          onAnimationEnd={() => setSpinning(false)}
        >
          <RefreshIcon />
        </button>
      </div>

      <nav id="session-list" className="session-list" aria-label="Saved sessions">
        {items.length === 0 ? (
          <div className="session-empty">No saved sessions yet.</div>
        ) : (
          items.map((s) => {
            const isActive = s.session_id === activeSessionId;
            return (
              <button
                key={s.session_id}
                type="button"
                className={`session-item${isActive ? " active" : ""}`}
                onClick={() => {
                  if (!streaming && s.session_id !== activeSessionId) {
                    onSelectSession(s.session_id);
                  }
                  onClose();
                }}
              >
                <div className="session-item-title">
                  <span className="session-item-id" title={s.session_id}>
                    {s.session_id}
                  </span>
                  <span className="session-item-badge">
                    {s.message_count ? `${s.message_count} msg` : "new"}
                  </span>
                </div>
                {s.preview ? <div className="session-item-preview">{s.preview}</div> : null}
              </button>
            );
          })
        )}
      </nav>

      <div className="popover-footer">
        <p className="privacy-note">
          <LockIcon />
          <span>
            Local in <code>./data</code> · synced with CLI
          </span>
        </p>
      </div>
    </div>
  );
}
