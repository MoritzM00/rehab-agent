import {
  type FormEvent,
  type KeyboardEvent,
  type ReactElement,
  type RefObject,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { computeSlashMatches, isExactSlashMatch, type SlashMatch } from "../lib/slash.ts";
import type { SessionSummary, SlashCommandInfo } from "../types/api.ts";
import { ArrowUpIcon, StopIcon } from "./Icons.tsx";
import { SlashMenu } from "./SlashMenu.tsx";

interface ComposerProps {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  value: string;
  onChange: (nextValue: string) => void;
  ready: boolean;
  streaming: boolean;
  commandRunning: boolean;
  commands: readonly SlashCommandInfo[];
  kbSlugs: readonly string[];
  exerciseSlugs: readonly string[];
  sessions: readonly SessionSummary[];
  onSubmitText: (text: string) => Promise<void>;
  onStop: () => void;
}

export function Composer({
  inputRef,
  value,
  onChange,
  ready,
  streaming,
  commandRunning,
  commands,
  kbSlugs,
  exerciseSlugs,
  sessions,
  onSubmitText,
  onStop,
}: ComposerProps): ReactElement {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [menuDismissed, setMenuDismissed] = useState(false);
  const [selectedIndex, setSelectedIndex] = useState(0);

  const slashMatches = useMemo(() => {
    if (streaming) return [];
    return computeSlashMatches(value, { commands, kbSlugs, exerciseSlugs, sessions });
  }, [streaming, value, commands, kbSlugs, exerciseSlugs, sessions]);

  const menuVisible = !streaming && !menuDismissed && slashMatches.length > 0;
  const clampedIndex =
    slashMatches.length > 0 ? Math.min(selectedIndex, slashMatches.length - 1) : 0;

  // Auto-resize textarea to content height (up to 200px).
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    if (value) {
      el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
    }
  }, [value, inputRef]);

  // Dismiss slash menu when clicking outside the composer.
  useEffect(() => {
    if (!menuVisible) return;
    const handleDocumentClick = (e: MouseEvent) => {
      if (wrapRef.current && e.target instanceof Node && !wrapRef.current.contains(e.target)) {
        setMenuDismissed(true);
      }
    };
    document.addEventListener("click", handleDocumentClick);
    return () => document.removeEventListener("click", handleDocumentClick);
  }, [menuVisible]);

  const applySlashItem = async (item: SlashMatch, submitIfReady: boolean) => {
    setSelectedIndex(0);
    if (submitIfReady && item.autoSubmit) {
      if (!ready || streaming || commandRunning) return;
      setMenuDismissed(true);
      onChange("");
      await onSubmitText(item.insertText);
      return;
    }
    setMenuDismissed(false);
    onChange(item.insertText);
    inputRef.current?.focus();
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;

    if (menuVisible && slashMatches.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSelectedIndex((prev) => (prev + 1) % slashMatches.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setSelectedIndex((prev) => (prev - 1 + slashMatches.length) % slashMatches.length);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMenuDismissed(true);
        return;
      }
      if (e.key === "Tab") {
        e.preventDefault();
        const selected = slashMatches[clampedIndex];
        if (selected) {
          void applySlashItem(selected, false);
        }
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) {
        const selected = slashMatches[clampedIndex];
        if (selected && !isExactSlashMatch(value, selected)) {
          e.preventDefault();
          void applySlashItem(selected, true);
          return;
        }
      }
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      e.currentTarget.form?.requestSubmit();
    }
  };

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const trimmed = value.trim();
    if (!trimmed || !ready || streaming || commandRunning) return;
    setMenuDismissed(true);
    setSelectedIndex(0);
    onChange("");
    await onSubmitText(trimmed);
  };

  const activeDescendant = menuVisible ? `slash-option-${clampedIndex}` : undefined;

  return (
    <footer className="composer-shell">
      <div className="composer-wrap" id="composer-wrap" ref={wrapRef}>
        <SlashMenu
          matches={slashMatches}
          selectedIndex={clampedIndex}
          visible={menuVisible}
          onSelect={(item) => {
            void applySlashItem(item, true);
          }}
        />
        <form id="composer-form" className="composer-form" onSubmit={handleSubmit}>
          <textarea
            ref={inputRef}
            id="message-input"
            role="combobox"
            rows={1}
            placeholder="Ask about your rehab, log a check-in, or type /help…"
            aria-label="Chat message"
            aria-autocomplete="list"
            aria-controls="slash-menu"
            aria-expanded={menuVisible}
            aria-activedescendant={activeDescendant}
            maxLength={32000}
            disabled={streaming}
            value={value}
            onChange={(e) => {
              setMenuDismissed(false);
              setSelectedIndex(0);
              onChange(e.target.value);
            }}
            onKeyDown={handleKeyDown}
          />
          <div className="composer-buttons">
            <button
              id="stop-btn"
              className="round-btn stop"
              type="button"
              aria-label="Stop generating"
              title="Stop"
              hidden={!streaming}
              onClick={onStop}
            >
              <StopIcon />
            </button>
            <button
              id="send-btn"
              className="round-btn send"
              type="submit"
              aria-label="Send message"
              title="Send"
              hidden={streaming}
              disabled={!ready || commandRunning || !value.trim()}
            >
              <ArrowUpIcon />
            </button>
          </div>
        </form>
      </div>
      <p className="composer-hint">
        <kbd>Enter</kbd> to send · <kbd>Shift</kbd>+<kbd>Enter</kbd> for newline · <kbd>/</kbd> for
        commands · Educational support only — follow your clinician’s advice
      </p>
    </footer>
  );
}
